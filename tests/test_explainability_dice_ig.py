"""Unit and integration tests for DiCE, Integrated Gradients, and Predictor.explain()."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from src.explainability import (
    DiceExplainer,
    IntegratedGradientsExplainer,
    ReportGenerator,
)
from src.inference.predictor import Predictor
from src.utils import load_dl_model


class TestDiceExplainer(unittest.TestCase):
    """Tests for DiceExplainer with float32 DataFrames and constraints."""

    def setUp(self) -> None:
        rng = np.random.default_rng(42)
        n_rows = 120
        x1 = rng.normal(0.0, 1.0, n_rows).astype(np.float32)
        x2 = rng.normal(0.0, 1.0, n_rows).astype(np.float32)
        x3 = rng.normal(0.0, 1.0, n_rows).astype(np.float32)
        y = ((x1 + 0.8 * x2 - 0.5 * x3) > 0.2).astype(int)

        self.feature_names = ["f1", "f2", "f3"]
        self.df = pd.DataFrame({"f1": x1, "f2": x2, "f3": x3, "TARGET": y})
        self.model = LogisticRegression(random_state=42)
        self.model.fit(self.df[self.feature_names], self.df["TARGET"])

    def test_float32_constraints_and_exports(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            explainer = DiceExplainer(
                model=self.model,
                dataframe=self.df,
                continuous_features=self.feature_names,
                target_name="TARGET",
                output_dir=tmpdir,
            )
            explainer.load_constraints(
                immutable_features=["f3"],
                permitted_range={"f1": [-3.0, 3.0], "f2": [-3.0, 3.0]},
            )

            # Pick a positive-class sample and ask for opposite class
            pos_idx = int((self.model.predict(self.df[self.feature_names]) == 1).argmax())
            query = self.df[self.feature_names].iloc[[pos_idx]]

            cfs = explainer.generate_counterfactuals(
                query_instance=query,
                total_cfs=2,
                desired_class="opposite",
            )
            summary = explainer.summary(cfs)
            self.assertEqual(summary["total_counterfactuals"], 2)
            self.assertTrue(summary["prediction_changed"])

            changes = explainer.extract_changes(cfs, query)
            self.assertFalse(changes.empty)
            self.assertNotIn("f3", changes["feature"].tolist())

            csv_path = explainer.save_csv(cfs, "test_cfs.csv")
            json_path = explainer.save_json(cfs, "test_cfs.json")
            self.assertTrue(csv_path.is_file())
            self.assertTrue(json_path.is_file())
            with open(json_path, "r", encoding="utf-8") as fh:
                records = json.load(fh)
            self.assertEqual(len(records), 2)


class TestIntegratedGradientsExplainer(unittest.TestCase):
    """Tests for IntegratedGradientsExplainer on Keras models."""

    def test_explain_completeness_and_visualization(self) -> None:
        import tensorflow as tf

        model = tf.keras.Sequential(
            [
                tf.keras.Input(shape=(4,)),
                tf.keras.layers.Dense(8, activation="relu"),
                tf.keras.layers.Dense(1, activation="sigmoid"),
            ]
        )
        x_sample = pd.DataFrame(
            [[0.5, -1.2, 0.8, 0.3]],
            columns=["a", "b", "c", "d"],
        )
        baseline = pd.DataFrame(
            [[0.0, 0.0, 0.0, 0.0]],
            columns=["a", "b", "c", "d"],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            explainer = IntegratedGradientsExplainer(
                model=model,
                feature_names=["a", "b", "c", "d"],
                output_dir=tmpdir,
            )
            importance = explainer.explain(x_sample, baseline=baseline, steps=100)
            self.assertEqual(list(importance.columns), ["Feature", "Importance", "Abs_Importance"])
            self.assertEqual(len(importance), 4)

            # Verify completeness axiom: sum(IG) ~= f(x) - f(baseline)
            fx = float(model(x_sample.to_numpy(dtype=np.float32), training=False).numpy()[0, 0])
            fb = float(model(baseline.to_numpy(dtype=np.float32), training=False).numpy()[0, 0])
            self.assertAlmostEqual(float(importance["Importance"].sum()), fx - fb, places=2)

            plot_path = explainer.visualize(importance, top_n=4, filename="ig.png", show=False)
            self.assertIsNotNone(plot_path)
            self.assertTrue(Path(plot_path).is_file())

            csv_path = explainer.save_csv(importance, "ig.csv")
            json_path = explainer.save_json(importance, "ig.json")
            self.assertTrue(csv_path.is_file())
            self.assertTrue(json_path.is_file())

            summary = explainer.summary(importance, top_n=2)
            self.assertEqual(summary["method"], "Integrated Gradients")
            self.assertEqual(len(summary["top_features"]), 2)

    def test_repo_neural_network_artifact_loads_and_explains(self) -> None:
        nn_path = Path("models/neural_network.keras")
        if not nn_path.is_file():
            self.skipTest("models/neural_network.keras not present")

        model = load_dl_model(nn_path)
        n_features = int(model.input_shape[-1])
        feature_names = [f"f_{i}" for i in range(n_features)]
        sample = pd.DataFrame([np.linspace(-0.5, 0.5, n_features)], columns=feature_names)

        with tempfile.TemporaryDirectory() as tmpdir:
            explainer = IntegratedGradientsExplainer(
                model=model,
                feature_names=feature_names,
                output_dir=tmpdir,
            )
            importance = explainer.explain(sample, steps=30)
            self.assertEqual(len(importance), n_features)
            self.assertFalse(importance["Importance"].isna().any())


class TestPredictorExplain(unittest.TestCase):
    """Tests for Predictor.explain() across SHAP, LIME, DiCE, and IG."""

    def test_predictor_explain_ml_and_dl(self) -> None:
        import tensorflow as tf

        rng = np.random.default_rng(7)
        X = pd.DataFrame(rng.normal(0.0, 1.0, (80, 4)), columns=["f1", "f2", "f3", "f4"])
        y = ((X["f1"] + X["f2"]) > 0).astype(int)

        pipeline = Pipeline([("scaler", StandardScaler())])
        X_scaled = pipeline.fit_transform(X)

        rf = RandomForestClassifier(n_estimators=10, random_state=42)
        rf.fit(X_scaled, y)

        nn = tf.keras.Sequential(
            [
                tf.keras.Input(shape=(4,)),
                tf.keras.layers.Dense(4, activation="relu"),
                tf.keras.layers.Dense(1, activation="sigmoid"),
            ]
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pipe_path = tmp / "pipe.joblib"
            rf_path = tmp / "rf.joblib"
            nn_path = tmp / "nn.keras"
            joblib.dump(pipeline, pipe_path)
            joblib.dump(rf, rf_path)
            nn.save(nn_path)

            ml_predictor = Predictor(str(rf_path), str(pipe_path))
            sample = X.iloc[[0]]

            shap_res = ml_predictor.explain(sample, method="shap")
            self.assertEqual(shap_res["method"], "shap")

            lime_res = ml_predictor.explain(
                sample,
                method="lime",
                training_data=X_scaled,
                num_samples=50,
            )
            self.assertEqual(lime_res["method"], "lime")
            self.assertTrue(len(lime_res["contributions"]) > 0)

            scaled_df = pd.DataFrame(X_scaled, columns=["f1", "f2", "f3", "f4"])
            scaled_df["TARGET"] = y.to_numpy()
            pos_idx = int((rf.predict(X_scaled) == 1).argmax())
            dice_res = ml_predictor.explain(
                X.iloc[[pos_idx]],
                method="dice",
                dataframe=scaled_df,
                continuous_features=["f1", "f2", "f3", "f4"],
                total_cfs=1,
            )
            self.assertEqual(dice_res["method"], "dice")
            self.assertEqual(dice_res["summary"]["total_counterfactuals"], 1)

            dl_predictor = Predictor(str(nn_path), str(pipe_path))
            ig_res = dl_predictor.explain(sample, method="integrated_gradients", steps=20)
            self.assertEqual(ig_res["method"], "integrated_gradients")
            self.assertEqual(len(ig_res["attributions"]), 4)

            with self.assertRaises(ValueError):
                ml_predictor.explain(sample, method="unknown_method")


if __name__ == "__main__":
    unittest.main()
