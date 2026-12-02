"""
=========================================================
Prediction Module

Loads trained models and preprocessing pipeline
to perform inference.

Author: Anurag Kashyap
=========================================================
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
try:
    import tensorflow as tf
except ImportError:
    tf = None

logger = logging.getLogger(__name__)

class Predictor:
    """
    Generic prediction class for all supported models.
    """
    def __init__(self,model_path: str,pipeline_path: str,) -> None:
        self.model_path = Path(model_path)
        self.pipeline_path = Path(pipeline_path)

        self.model: Any = None
        self.pipeline: Any = None

        self.load_model()
        self.load_pipeline()

    def load_model(self) -> None:
        logger.info("Loading trained model...")

        suffix = self.model_path.suffix.lower()

        if suffix in [".keras", ".h5"]:
            global tf
            if tf is None:
                import tensorflow as tf
            try:
                self.model = tf.keras.models.load_model(self.model_path)
            except (TypeError, ModuleNotFoundError, ValueError) as exc:
                logger.warning(
                    "Standard Keras load_model failed (%s); retrying with compile=False.",
                    exc,
                )
                self.model = tf.keras.models.load_model(self.model_path, compile=False)
        else:
            self.model = joblib.load(self.model_path)

        logger.info("Model loaded successfully.")

    def load_pipeline(self) -> None:
        logger.info("Loading preprocessing pipeline...")
        self.pipeline = joblib.load(self.pipeline_path)
        logger.info("Pipeline loaded successfully.")

    def preprocess(self, data: pd.DataFrame) -> np.ndarray:
        logger.info("Preprocessing input data...")
        if self.pipeline is None:
            raise RuntimeError("Preprocessing pipeline is not loaded.")

        return self.pipeline.transform(data)

    def predict(self, data: pd.DataFrame) -> dict:
        """
        Predict the class label for the given input data.

        Parameters
        ----------
        data : pd.DataFrame
        Raw input data.

        Returns
        -------
        dict
        Prediction results.
        """

        logger.info("Running prediction...")

        X = self.preprocess(data)

        is_keras = False
        if tf is not None and isinstance(self.model, getattr(tf.keras, "Model", object)):
            is_keras = True
        elif "keras" in type(self.model).__module__.lower():
            is_keras = True

        # TensorFlow Model
        if is_keras:
            probability = float(self.model.predict(X, verbose=0)[0][0])
            prediction = int(probability >= 0.5)

        # Scikit-Learn Models
        else:
            prediction = int(self.model.predict(X)[0])

            if hasattr(self.model, "predict_proba"):
                probability = float(self.model.predict_proba(X)[0][1])
            else:
                probability = None

        logger.info("Prediction completed.")

        return {
            "prediction": prediction,
            "probability": probability,
            "model_type": type(self.model).__name__,
        }

    def predict_proba(self, data: pd.DataFrame) -> float:
        """
        Return probability of positive class.
        """

        X = self.preprocess(data)

        is_keras = False
        if tf is not None and isinstance(self.model, getattr(tf.keras, "Model", object)):
            is_keras = True
        elif "keras" in type(self.model).__module__.lower():
            is_keras = True

        if is_keras:
            probability = float(self.model.predict(X, verbose=0)[0][0])
        elif hasattr(self.model, "predict_proba"):
            probability = float(self.model.predict_proba(X)[0][1])
        else:
            probability = float(self.model.predict(X)[0])

        return probability
    def _classify_risk(self,probability: float,) -> str:
        """
        Convert probability into a risk category.
        """
        if probability < 0.20:
            return "Low Risk"
        elif probability < 0.40:
            return "Moderate Risk"
        elif probability < 0.60:
            return "High Risk"
        else:
            return "Very High Risk"

    def health_check(self) -> bool:
        """
        Check whether model and preprocessing pipeline
        are loaded correctly.
        """

        model_loaded = self.model is not None
        pipeline_loaded = self.pipeline is not None

        return model_loaded and pipeline_loaded

    def _get_feature_names(self, num_features: int, data: pd.DataFrame | None = None) -> list[str]:
        """Resolve feature names from the fitted pipeline or fallback indices."""
        if self.pipeline is not None and hasattr(self.pipeline, "get_feature_names_out"):
            try:
                names = list(self.pipeline.get_feature_names_out())
                if len(names) == num_features:
                    return names
            except Exception:
                pass
        if isinstance(data, pd.DataFrame) and len(data.columns) == num_features:
            return list(data.columns)
        return [f"feature_{idx}" for idx in range(num_features)]

    def explain(
        self,
        data: pd.DataFrame,
        method: str = "shap",
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Generate explanation for a prediction.

        Parameters
        ----------
        data : pd.DataFrame
            Input sample.
        method : str
            Explainability method ('shap', 'lime', 'dice', or 'integrated_gradients').
        **kwargs : Any
            Method-specific configuration (e.g., background_data, training_data,
            dataframe, continuous_features, baseline, steps).

        Returns
        -------
        dict[str, Any]
            Structured explanation payload for the requested method.
        """
        method_key = method.strip().lower()
        X = self.preprocess(data)
        feature_names = kwargs.pop("feature_names", None) or self._get_feature_names(
            X.shape[1],
            data=data,
        )

        if method_key == "shap":
            from src.explainability.shap_explainer import SHAPExplainerFactory

            background_data = kwargs.pop("background_data", None)
            explainer = SHAPExplainerFactory.create(
                self.model,
                feature_names,
                background_data=background_data,
            )
            shap_values = explainer.compute_shap_values(X)
            return {
                "method": "shap",
                "explainer": type(explainer).__name__,
                "shap_values": shap_values,
                "feature_names": feature_names,
            }

        if method_key == "lime":
            from src.explainability.lime_explainer import LimeExplainer

            training_data = kwargs.pop("training_data", None)
            if training_data is None:
                raise ValueError("training_data is required for LIME explanations.")
            num_samples = kwargs.pop("num_samples", 100)
            explainer = LimeExplainer(
                self.model,
                X_train=training_data,
                feature_names=feature_names,
                **kwargs,
            )
            explanation = explainer.explain_instance(X[0], num_samples=num_samples)
            return {
                "method": "lime",
                "explanation": explanation,
                "contributions": explainer.feature_importance(explanation),
            }

        if method_key == "dice":
            from src.explainability.dice_explainer import DiceExplainer

            reference_data = kwargs.pop("dataframe", kwargs.pop("reference_data", None))
            if reference_data is None:
                raise ValueError(
                    "dataframe (or reference_data) containing the target column is required for DiCE explanations."
                )
            target_name = kwargs.pop("target_name", "TARGET")
            continuous_features = kwargs.pop("continuous_features", None) or [
                col for col in feature_names if col != target_name
            ]
            total_cfs = kwargs.pop("total_cfs", 3)
            desired_class = kwargs.pop("desired_class", "opposite")
            features_to_vary = kwargs.pop("features_to_vary", "all")
            immutable_features = kwargs.pop("immutable_features", None)
            permitted_range = kwargs.pop("permitted_range", None)

            explainer = DiceExplainer(
                model=self.model,
                dataframe=reference_data,
                continuous_features=continuous_features,
                target_name=target_name,
                **kwargs,
            )
            if immutable_features is not None or permitted_range is not None:
                explainer.load_constraints(
                    immutable_features=immutable_features,
                    permitted_range=permitted_range,
                )

            query_df = pd.DataFrame(X[:1], columns=feature_names)
            counterfactuals = explainer.generate_counterfactuals(
                query_instance=query_df,
                total_cfs=total_cfs,
                desired_class=desired_class,
                features_to_vary=features_to_vary,
            )
            return {
                "method": "dice",
                "counterfactuals": counterfactuals,
                "summary": explainer.summary(counterfactuals),
                "changes": explainer.extract_changes(counterfactuals, query_df),
            }

        if method_key in {"integrated_gradients", "ig"}:
            from src.explainability.integrated_gradients import IntegratedGradientsExplainer

            baseline = kwargs.pop("baseline", None)
            steps = kwargs.pop("steps", 50)
            target_class_idx = kwargs.pop("target_class_idx", None)

            explainer = IntegratedGradientsExplainer(
                model=self.model,
                feature_names=feature_names,
                **kwargs,
            )
            query_df = pd.DataFrame(X[:1], columns=feature_names)
            attributions = explainer.explain(
                input_data=query_df,
                baseline=baseline,
                steps=steps,
                target_class_idx=target_class_idx,
            )
            return {
                "method": "integrated_gradients",
                "attributions": attributions,
                "summary": explainer.summary(attributions),
            }

        raise ValueError(f"Unsupported explanation method: {method}")
        

