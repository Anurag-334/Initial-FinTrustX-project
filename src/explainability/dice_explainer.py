"""
===========================================================
DiCE Counterfactual Explainer

Generates actionable counterfactual explanations using
DiCE (Diverse Counterfactual Explanations).

Author: Anurag Kashyap
===========================================================
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd

if TYPE_CHECKING:
    import dice_ml
else:
    try:
        import dice_ml
    except ImportError:
        dice_ml = None

try:
    from tensorflow.keras import Model as KerasModel
except ImportError:
    KerasModel = None

from src.explainability.base_explainer import BaseExplainer

logger = logging.getLogger(__name__)


class DiceExplainer(BaseExplainer):
    """
    Generates counterfactual explanations using DiCE.
    """

    def __init__(
        self,
        model: Any,
        dataframe: pd.DataFrame,
        continuous_features: list[str],
        target_name: str = "TARGET",
        output_dir: str = "reports/explainability",
        method: str = "random",
        random_seed: int | None = 42,
    ) -> None:
        if target_name not in dataframe.columns:
            raise ValueError(
                f"Target column '{target_name}' not found in dataframe."
            )

        if len(continuous_features) == 0:
            raise ValueError("continuous_features cannot be empty.")

        if dataframe.empty:
            raise ValueError("Training dataframe is empty.")

        if dice_ml is None:
            raise ImportError(
                "dice-ml is required for DiCE explainability. Install it with 'pip install dice-ml'."
            )

        feature_names = [col for col in dataframe.columns if col != target_name]
        super().__init__(model=model, feature_names=feature_names, output_dir=output_dir)

        self.dataframe = self._prepare_dataframe(dataframe, continuous_features, target_name)
        self.continuous_features = list(continuous_features)
        self.target_name = target_name
        self.method = method
        self.random_seed = random_seed

        self.immutable_features: list[str] = []
        self.permitted_range: dict[str, list] = {}

        self.backend = self._detect_backend()
        self.data_interface = self._create_data_interface()
        self.model_interface = self._create_model_interface()
        self.dice: Any = dice_ml.Dice(
            self.data_interface,
            self.model_interface,
            method=self.method,
        )

    @staticmethod
    def _prepare_dataframe(
        df: pd.DataFrame,
        continuous_features: list[str],
        target_name: str | None = None,
    ) -> pd.DataFrame:
        """Cast continuous columns to float64 to avoid pandas Copy-on-Write/float32 errors in dice-ml."""
        prepared = df.copy()
        for col in continuous_features:
            if col in prepared.columns:
                prepared[col] = prepared[col].astype("float64")
        if target_name and target_name in prepared.columns:
            prepared[target_name] = prepared[target_name].astype(int)
        return prepared

    def _detect_backend(self) -> str:
        if KerasModel is not None and isinstance(self.model, KerasModel):
            logger.info("TensorFlow backend detected.")
            return "TF2"

        logger.info("Scikit-Learn backend detected.")
        return "sklearn"

    def _create_data_interface(self) -> dice_ml.Data:
        logger.info("Creating DiCE data interface...")

        return dice_ml.Data(
            dataframe=self.dataframe,
            continuous_features=self.continuous_features,
            outcome_name=self.target_name,
        )

    def _create_model_interface(self) -> dice_ml.Model:
        logger.info("Creating DiCE model interface...")

        return dice_ml.Model(
            model=self.model,
            backend=self.backend, # pyright: ignore[reportArgumentType]
        )
    def load_constraints(self,immutable_features: list[str] | None = None,permitted_range: dict[str, list] | None = None,) -> None:
        """
        Load feature constraints for counterfactual generation.

        Parameters
        ----------
        immutable_features : list[str], optional
        Features that should never be modified.

        permitted_range : dict, optional
        Allowed range for continuous features.
        """

        self.immutable_features = immutable_features or []
        self.permitted_range = permitted_range or {}

        logger.info("Constraints loaded successfully.")

    def _resolve_features_to_vary(self, features_to_vary: str | list[str]) -> str | list[str]:
        """Resolve mutable features while honoring immutable_features constraints."""
        if features_to_vary == "all":
            if self.immutable_features:
                return [
                    col for col in self.feature_names
                    if col not in self.immutable_features
                ]
            return "all"
        if isinstance(features_to_vary, (list, tuple)):
            return [col for col in features_to_vary if col not in self.immutable_features]
        return features_to_vary

    @staticmethod
    def _extract_cfs_dataframe(counterfactuals) -> pd.DataFrame:
        """Safely extract the generated counterfactuals DataFrame from a DiCE result."""
        examples = getattr(counterfactuals, "cf_examples_list", None) or []
        if not examples or examples[0].final_cfs_df is None:
            return pd.DataFrame()
        return examples[0].final_cfs_df

    def generate_counterfactuals(
        self,
        query_instance: pd.DataFrame,
        total_cfs: int = 5,
        desired_class: str | int = "opposite",
        features_to_vary: str | list[str] = "all",
        random_seed: int | None = None,
        **kwargs: Any,
    ):
        """
        Generate counterfactual explanations.

        Parameters
        ----------
        query_instance : pd.DataFrame
            Single input sample (without target column, or target column will be dropped).
        total_cfs : int
            Number of counterfactuals.
        desired_class : str | int
            Desired prediction class ('opposite' or class label).
        features_to_vary : str | list[str]
            Features allowed to change.
        random_seed : int, optional
            Random seed for stochastic DiCE methods.
        """
        logger.info("Generating counterfactual explanations...")

        if self.dice is None:
            raise RuntimeError("DiCE explainer has not been initialized.")

        query = query_instance.copy()
        if self.target_name in query.columns:
            query = query.drop(columns=[self.target_name])
        if all(col in query.columns for col in self.feature_names):
            query = query[self.feature_names]
        query = self._prepare_dataframe(query, self.continuous_features)

        resolved_features = self._resolve_features_to_vary(features_to_vary)
        permitted = self.permitted_range or None

        gen_kwargs: dict[str, Any] = {
            "query_instances": query,
            "total_CFs": total_cfs,
            "desired_class": desired_class,
            "features_to_vary": resolved_features,
            "permitted_range": permitted,
            **kwargs,
        }
        if self.method == "random":
            seed_to_use = self.random_seed if random_seed is None else random_seed
            if seed_to_use is not None and "random_seed" not in gen_kwargs:
                gen_kwargs["random_seed"] = seed_to_use

        counterfactuals = self.dice.generate_counterfactuals(**gen_kwargs)

        logger.info("Counterfactual generation completed.")
        return counterfactuals

    def extract_changes(
        self,
        counterfactuals,
        query_instance: pd.DataFrame,
        atol: float = 1e-6,
    ) -> pd.DataFrame:
        """
        Return a tidy table of feature-level changes between query_instance and counterfactuals.
        """
        cf_df = self._extract_cfs_dataframe(counterfactuals)
        if cf_df.empty:
            return pd.DataFrame(
                columns=["counterfactual_id", "feature", "original_value", "counterfactual_value", "delta"]
            )

        query_row = query_instance.iloc[0]
        feature_cols = [col for col in self.feature_names if col in cf_df.columns and col in query_row.index]

        rows = []
        for cf_idx, (_, cf_row) in enumerate(cf_df[feature_cols].iterrows(), start=1):
            for col in feature_cols:
                orig_val = query_row[col]
                cf_val = cf_row[col]
                if pd.isna(orig_val) and pd.isna(cf_val):
                    continue
                if isinstance(orig_val, (int, float)) and isinstance(cf_val, (int, float)):
                    if abs(float(cf_val) - float(orig_val)) <= atol:
                        continue
                    delta: float | None = float(cf_val) - float(orig_val)
                else:
                    if orig_val == cf_val:
                        continue
                    delta = None
                rows.append(
                    {
                        "counterfactual_id": cf_idx,
                        "feature": col,
                        "original_value": orig_val,
                        "counterfactual_value": cf_val,
                        "delta": delta,
                    }
                )
        return pd.DataFrame(rows)

    def visualize(self, counterfactuals, show_only_changes: bool = True) -> None:
        """
        Display generated counterfactual explanations.

        Parameters
        ----------
        counterfactuals
            DiCE generated counterfactual object.
        show_only_changes : bool, default=True
            Show only changed features.
        """
        logger.info("Visualizing counterfactual explanations...")
        counterfactuals.visualize_as_dataframe(show_only_changes=show_only_changes)

    def save_csv(self, counterfactuals, filename: str = "counterfactuals.csv") -> Path:
        """
        Save counterfactual explanations as CSV.
        """
        logger.info("Saving counterfactuals as CSV...")
        output_path = self.output_dir / filename
        df = self._extract_cfs_dataframe(counterfactuals)
        df.to_csv(output_path, index=False)
        logger.info(f"Saved: {output_path}")
        return output_path

    def save_json(self, counterfactuals, filename: str = "counterfactuals.json") -> Path:
        """
        Save counterfactual explanations as JSON.
        """
        logger.info("Saving counterfactuals as JSON...")
        output_path = self.output_dir / filename
        df = self._extract_cfs_dataframe(counterfactuals)
        data = df.to_dict(orient="records")
        with open(output_path, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=4)
        logger.info(f"Saved: {output_path}")
        return output_path

    def summary(self, counterfactuals) -> dict:
        """
        Return a summary of generated counterfactuals.
        """
        df = self._extract_cfs_dataframe(counterfactuals)
        return {
            "total_counterfactuals": len(df),
            "features": list(df.columns),
            "prediction_changed": len(df) > 0,
            "method": self.method,
            "backend": self.backend,
        }
    

    
