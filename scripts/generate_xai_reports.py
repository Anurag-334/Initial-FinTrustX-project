"""Generate DiCE counterfactual and Integrated Gradients explainability reports."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import DATA_DIR, MODEL_DIR, REPORT_DIR, TARGET_COLUMN
from src.explainability import (
    DiceExplainer,
    IntegratedGradientsExplainer,
    ReportGenerator,
)
from src.utils import load_dl_model, setup_logger

logger = setup_logger()


def run_dice_reports(output_dir: Path) -> list[Path]:
    """Generate DiCE counterfactual reports for the 341-feature XGBoost champion."""
    xgb_path = MODEL_DIR / "xgboost.joblib"
    feature_names_path = MODEL_DIR / "preprocessed_feature_names.csv"
    train_path = DATA_DIR / "processed_train.parquet"
    test_path = DATA_DIR / "processed_test.parquet"

    model = joblib.load(xgb_path)
    feature_names = pd.read_csv(feature_names_path)["feature_name"].tolist()

    train_df = pd.read_parquet(train_path, columns=feature_names + [TARGET_COLUMN])
    reference_df = train_df.sample(n=min(2000, len(train_df)), random_state=42).reset_index(drop=True)

    test_df = pd.read_parquet(test_path, columns=feature_names).iloc[:1000]
    probs = model.predict_proba(test_df)[:, 1]
    query_idx = int(np.argmax(probs))
    query_instance = test_df.iloc[[query_idx]].copy()

    logger.info(
        "Running DiCE for test sample %d (predicted default probability=%.4f)",
        query_idx,
        float(probs[query_idx]),
    )

    dice_dir = output_dir / "dice"
    explainer = DiceExplainer(
        model=model,
        dataframe=reference_df,
        continuous_features=feature_names,
        target_name=TARGET_COLUMN,
        output_dir=str(dice_dir),
    )
    immutable_cols = [
        col
        for col in feature_names
        if "SK_ID" in col.upper() or "CODE_GENDER" in col.upper() or "DAYS_BIRTH" in col.upper()
    ]
    explainer.load_constraints(immutable_features=immutable_cols)

    counterfactuals = explainer.generate_counterfactuals(
        query_instance=query_instance,
        total_cfs=3,
        desired_class="opposite",
    )
    changes_df = explainer.extract_changes(counterfactuals, query_instance)
    summary = explainer.summary(counterfactuals)
    summary["original_probability"] = round(float(probs[query_idx]), 6)

    cf_df = counterfactuals.cf_examples_list[0].final_cfs_df
    if cf_df is not None and not cf_df.empty:
        cf_probs = model.predict_proba(cf_df[feature_names])[:, 1]
        summary["counterfactual_probabilities"] = [round(float(p), 6) for p in cf_probs]

    reporter = ReportGenerator(output_dir=str(dice_dir))
    saved = [
        explainer.save_csv(counterfactuals, "counterfactuals.csv"),
        explainer.save_json(counterfactuals, "counterfactuals.json"),
        reporter.save_csv(changes_df, "counterfactual_changes.csv"),
        reporter.save_summary(summary, "dice_summary.json"),
    ]
    return saved


def run_ig_reports(output_dir: Path) -> list[Path]:
    """Generate Integrated Gradients reports for the Keras Neural Network artifact."""
    nn_path = MODEL_DIR / "neural_network.keras"
    best_model_path = MODEL_DIR / "best_model.joblib"
    test_path = DATA_DIR / "processed_test.parquet"

    nn_model = load_dl_model(nn_path)
    expected_dim = int(nn_model.input_shape[-1])

    best_model = joblib.load(best_model_path) if best_model_path.is_file() else None
    if (
        best_model is not None
        and hasattr(best_model, "feature_names_in_")
        and len(best_model.feature_names_in_) == expected_dim
    ):
        nn_cols = [str(c) for c in best_model.feature_names_in_]
    else:
        nn_cols = pd.read_csv(MODEL_DIR / "preprocessed_feature_names.csv")["feature_name"].tolist()[:expected_dim]

    test_df = pd.read_parquet(test_path, columns=nn_cols).iloc[:1000]
    nn_probs = nn_model.predict(test_df.to_numpy(dtype=np.float32), verbose=0).reshape(-1)
    query_idx = int(np.argmax(nn_probs))
    query_instance = test_df.iloc[[query_idx]].copy()

    logger.info(
        "Running Integrated Gradients for test sample %d (NN probability=%.4f)",
        query_idx,
        float(nn_probs[query_idx]),
    )

    ig_dir = output_dir / "integrated_gradients"
    explainer = IntegratedGradientsExplainer(
        model=nn_model,
        feature_names=nn_cols,
        output_dir=str(ig_dir),
    )
    attributions = explainer.explain(query_instance, steps=50)
    plot_path = explainer.visualize(
        attributions,
        top_n=15,
        filename="integrated_gradients.png",
        show=False,
    )
    summary = explainer.summary(attributions, top_n=15)
    summary["predicted_probability"] = round(float(nn_probs[query_idx]), 6)

    reporter = ReportGenerator(output_dir=str(ig_dir))
    saved = [
        explainer.save_csv(attributions, "integrated_gradients.csv"),
        explainer.save_json(attributions, "integrated_gradients.json"),
        reporter.save_summary(summary, "ig_summary.json"),
    ]
    if plot_path is not None:
        saved.append(plot_path)
    return saved


def main() -> None:
    output_dir = REPORT_DIR / "explainability"
    output_dir.mkdir(parents=True, exist_ok=True)

    dice_files = run_dice_reports(output_dir)
    ig_files = run_ig_reports(output_dir)

    for path in dice_files + ig_files:
        logger.info("Generated artifact: %s (exists=%s)", path, Path(path).is_file())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
