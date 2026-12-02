"""
=========================================================
Integrated Gradients Explainer

TensorFlow implementation of Integrated Gradients
for Neural Networks.

Author : Anurag Kashyap
=========================================================
"""

from __future__ import annotations

import logging
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
try:
    import tensorflow as tf
except ImportError:
    tf = None

from src.explainability.base_explainer import BaseExplainer

logger = logging.getLogger(__name__)

class IntegratedGradientsExplainer(BaseExplainer):
    """
    Integrated Gradients for TensorFlow models.
    """

    def __init__(
        self,
        model: tf.keras.Model,
        feature_names: list[str] | None = None,
        output_dir: str = "reports/explainability",
    ) -> None:
        if tf is None:
            raise ImportError(
                "tensorflow is required for IntegratedGradientsExplainer."
            )
        super().__init__(model=model, feature_names=feature_names, output_dir=output_dir)
        logger.info("Integrated Gradients Explainer initialized.")

    def interpolate_inputs(
        self,
        baseline: tf.Tensor,
        input_tensor: tf.Tensor,
        steps: int = 50,
    ) -> tf.Tensor:
        """
        Build linear path interpolation between baseline and input_tensor.

        Returns a 2D tensor of shape (steps + 1, n_features) when a single sample
        is supplied, or (steps + 1, batch_size, n_features) for batches.
        """
        if steps <= 0:
            raise ValueError("steps must be a positive integer.")

        alphas = tf.linspace(0.0, 1.0, steps + 1)

        if len(input_tensor.shape) == 2 and input_tensor.shape[0] == 1:
            return baseline + tf.reshape(alphas, (-1, 1)) * (input_tensor - baseline)

        interpolated = [baseline + alpha * (input_tensor - baseline) for alpha in alphas]
        return tf.stack(interpolated)

    def compute_gradients(
        self,
        interpolated_inputs: tf.Tensor,
        target_class_idx: int | None = None,
    ) -> tf.Tensor:
        """
        Compute gradients of the model output with respect to
        the interpolated inputs.

        Parameters
        ----------
        interpolated_inputs : tf.Tensor
            Interpolated samples.
        target_class_idx : int, optional
            Target class index.

        Returns
        -------
        tf.Tensor
            Computed gradients matching interpolated_inputs shape.
        """
        original_shape = tf.shape(interpolated_inputs)
        needs_flatten = len(interpolated_inputs.shape) == 3

        if needs_flatten:
            flat_inputs = tf.reshape(interpolated_inputs, (-1, interpolated_inputs.shape[-1]))
        else:
            flat_inputs = interpolated_inputs

        with tf.GradientTape() as tape:
            tape.watch(flat_inputs)
            predictions = self.model(flat_inputs, training=False)

            if len(predictions.shape) == 1:
                outputs = predictions
            elif target_class_idx is None:
                outputs = predictions[:, 0]
            else:
                outputs = predictions[:, target_class_idx]

        gradients = tape.gradient(outputs, flat_inputs)
        if gradients is None:
            raise RuntimeError("Gradients could not be computed for the supplied model and inputs.")

        if needs_flatten:
            gradients = tf.reshape(gradients, original_shape)

        return tf.convert_to_tensor(gradients)

    def explain(
        self,
        input_data: pd.DataFrame | np.ndarray,
        baseline: pd.DataFrame | np.ndarray | None = None,
        steps: int = 50,
        target_class_idx: int | None = None,
    ) -> pd.DataFrame:
        """
        Generate Integrated Gradients attribution scores.

        Parameters
        ----------
        input_data : pd.DataFrame or np.ndarray
            Input sample (single row or 1D vector).
        baseline : pd.DataFrame or np.ndarray, optional
            Baseline sample (defaults to zero vector).
        steps : int
            Number of interpolation steps.
        target_class_idx : int, optional
            Target class index for multi-output models.

        Returns
        -------
        pd.DataFrame
            Feature attribution scores sorted by absolute magnitude.
        """
        logger.info("Generating Integrated Gradients...")

        if isinstance(input_data, pd.DataFrame):
            columns = list(input_data.columns)
            input_array = input_data.to_numpy(dtype=np.float32)
        else:
            input_array = np.asarray(input_data, dtype=np.float32)
            if input_array.ndim == 1:
                input_array = input_array.reshape(1, -1)
            columns = (
                list(self.feature_names)
                if len(self.feature_names) == input_array.shape[1]
                else [f"feature_{i}" for i in range(input_array.shape[1])]
            )

        if input_array.shape[0] != 1:
            input_array = input_array[:1]

        input_tensor = tf.cast(input_array, tf.float32)
        if baseline is None:
            baseline_tensor = tf.zeros_like(input_tensor)
        elif isinstance(baseline, pd.DataFrame):
            baseline_array = baseline.to_numpy(dtype=np.float32)
            baseline_tensor = tf.cast(baseline_array[:1], tf.float32)
        else:
            baseline_array = np.asarray(baseline, dtype=np.float32)
            if baseline_array.ndim == 1:
                baseline_array = baseline_array.reshape(1, -1)
            baseline_tensor = tf.cast(baseline_array[:1], tf.float32)

        interpolated_inputs = self.interpolate_inputs(baseline_tensor, input_tensor, steps)
        gradients = self.compute_gradients(interpolated_inputs, target_class_idx=target_class_idx)

        # Trapezoidal Riemann approximation along the interpolation path
        trapezoidal_gradients = (gradients[:-1] + gradients[1:]) / 2.0
        avg_gradients = tf.reduce_mean(trapezoidal_gradients, axis=0)
        if len(avg_gradients.shape) == 1:
            avg_gradients = tf.expand_dims(avg_gradients, axis=0)

        integrated_gradients = (input_tensor - baseline_tensor) * avg_gradients
        attributions = integrated_gradients.numpy()[0]

        importance = pd.DataFrame(
            {
                "Feature": columns,
                "Importance": attributions,
                "Abs_Importance": np.abs(attributions),
            }
        )
        importance = importance.sort_values(
            by="Abs_Importance",
            ascending=False,
        ).reset_index(drop=True)

        logger.info("Integrated Gradients completed.")
        return importance

    def visualize(
        self,
        importance: pd.DataFrame,
        top_n: int = 10,
        filename: str | None = "integrated_gradients.png",
        show: bool = False,
    ) -> Path | None:
        """
        Visualize and optionally save the top feature importances.

        Parameters
        ----------
        importance : pd.DataFrame
            Output from explain().
        top_n : int
            Number of top features to display.
        filename : str or None
            Filename under output_dir to save the figure. Set None to skip saving.
        show : bool
            Whether to display the plot interactively via plt.show().
        """
        logger.info("Visualizing Integrated Gradients...")

        data = importance.head(top_n)
        colors = ["#d62728" if val >= 0 else "#1f77b4" for val in data["Importance"]]

        fig, ax = plt.subplots(figsize=(10, 6))
        ax.barh(data["Feature"], data["Importance"], color=colors)
        ax.axvline(0.0, color="#444444", linewidth=0.8, linestyle="--")
        ax.set_xlabel("Integrated Gradient Attribution")
        ax.set_ylabel("Feature")
        ax.set_title(f"Top {len(data)} Integrated Gradients Feature Attributions")
        ax.invert_yaxis()

        saved_path: Path | None = None
        if filename is not None:
            saved_path = self.output_dir / filename
            fig.tight_layout()
            fig.savefig(saved_path, dpi=300, bbox_inches="tight")
            logger.info(f"Saved Integrated Gradients plot: {saved_path}")

        if show:
            plt.show()
        else:
            plt.close(fig)

        return saved_path
    def save_csv(self,importance: pd.DataFrame,filename: str = "integrated_gradients.csv",):
        """
        Save feature importance to CSV.

        Parameters
        ----------
        importance : pd.DataFrame
        Output from explain().

        filename : str
        CSV filename.

        Returns
        -------
        Path
        Path to the saved CSV file.

        Notes
        -----
        Save feature importance to CSV.
        """

        path = self.output_dir / filename

        importance.to_csv(path,index=False,)

        logger.info(f"Saved CSV: {path}")

        return path
    def save_json(self,importance: pd.DataFrame,filename: str = "integrated_gradients.json",):
        """
        Save feature importance to JSON.

        Parameters
        ----------
        importance : pd.DataFrame
        Output from explain().

        filename : str
        JSON filename.

        Returns
        -------
        Path
        Path to the saved JSON file.

        Notes
        -----
        """
        path = self.output_dir / filename

        importance.to_json(path,orient="records",indent=4,)

        logger.info(f"Saved JSON: {path}")

        return path
    def summary(self,importance: pd.DataFrame,top_n: int = 10,) -> dict:
        """
        Generate a summary of feature importance.

        Parameters
        ----------
        importance : pd.DataFrame
        Output from explain().

        top_n : int
        Number of top features to include in the summary.

        Returns
        -------
        dict
        Summary of feature importance.
        """

        logger.info("Generating Integrated Gradients summary...")

        top_features = importance.head(top_n)

        return {
            "method": "Integrated Gradients",
            "total_features": len(importance),
            "top_features": top_features.to_dict(
                orient="records"
            ),
        }
