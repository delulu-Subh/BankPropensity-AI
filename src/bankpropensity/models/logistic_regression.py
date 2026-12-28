"""Binary logistic regression implemented from scratch with NumPy.

The objective is mean binary cross-entropy plus an optional L2 penalty on
weights (the intercept is not regularised):

    J(w, b) = mean(log(1 + exp(z)) - y*z) + (l2 / 2) * ||w||^2
    z       = X @ w + b

This implementation uses full-batch gradient descent and deterministic
zero initialisation. It is intended for education and controlled experiments,
not as a validated financial decision system by itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from numbers import Integral
from typing import Any

import numpy as np
from numpy.typing import ArrayLike, NDArray

FloatArray = NDArray[np.float64]


@dataclass(frozen=True)
class _TrainingData:
    features: FloatArray
    target: FloatArray


class LogisticRegressionScratch:
    """A transparent binary logistic-regression classifier.

    Parameters
    ----------
    learning_rate:
        Positive gradient-descent step size.
    epochs:
        Number of full-batch gradient updates.
    l2:
        Non-negative L2 regularisation strength. The intercept is not penalised.
    threshold:
        Probability threshold used by :meth:`predict`; must be in [0, 1].
    fit_intercept:
        Whether to learn an intercept term.

    Notes
    -----
    Features should be numeric and finite. Scale continuous columns and encode
    categorical columns in a separate preprocessing pipeline fitted on training
    data only. This estimator deliberately does not perform preprocessing.
    """

    def __init__(
        self,
        learning_rate: float = 0.05,
        epochs: int = 1_000,
        l2: float = 0.0,
        threshold: float = 0.5,
        fit_intercept: bool = True,
    ) -> None:
        self.learning_rate = self._validate_positive_float(learning_rate, "learning_rate")
        self.epochs = self._validate_epochs(epochs)
        self.l2 = self._validate_non_negative_float(l2, "l2")
        self.threshold = self._validate_threshold(threshold)
        if not isinstance(fit_intercept, bool):
            raise TypeError("fit_intercept must be a bool")
        self.fit_intercept = fit_intercept

        self.coef_: FloatArray | None = None
        self.intercept_: float | None = None
        self.classes_: NDArray[np.int64] | None = None
        self.loss_history_: list[float] = []
        self.n_iter_: int = 0
        self.n_features_in_: int | None = None
        self.is_fitted_: bool = False

    @staticmethod
    def _validate_positive_float(value: float, name: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float, np.number)):
            raise TypeError(f"{name} must be a real number")
        result = float(value)
        if not np.isfinite(result) or result <= 0.0:
            raise ValueError(f"{name} must be finite and greater than 0")
        return result

    @staticmethod
    def _validate_non_negative_float(value: float, name: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float, np.number)):
            raise TypeError(f"{name} must be a real number")
        result = float(value)
        if not np.isfinite(result) or result < 0.0:
            raise ValueError(f"{name} must be finite and non-negative")
        return result

    @staticmethod
    def _validate_epochs(value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, Integral):
            raise TypeError("epochs must be an integer")
        if value <= 0:
            raise ValueError("epochs must be greater than 0")
        return int(value)

    @staticmethod
    def _validate_threshold(value: float) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float, np.number)):
            raise TypeError("threshold must be a real number")
        result = float(value)
        if not np.isfinite(result) or not 0.0 <= result <= 1.0:
            raise ValueError("threshold must be finite and within [0, 1]")
        return result

    @staticmethod
    def _sigmoid(logits: ArrayLike) -> FloatArray:
        """Compute sigmoid without overflowing for large positive/negative logits."""
        values = np.asarray(logits, dtype=np.float64)
        probabilities = np.empty_like(values, dtype=np.float64)
        positive = values >= 0
        probabilities[positive] = 1.0 / (1.0 + np.exp(-values[positive]))
        exp_values = np.exp(values[~positive])
        probabilities[~positive] = exp_values / (1.0 + exp_values)
        return probabilities

    @staticmethod
    def _prepare_training_data(X: ArrayLike, y: ArrayLike) -> _TrainingData:
        try:
            features = np.asarray(X, dtype=np.float64)
            target = np.asarray(y, dtype=np.float64)
        except (TypeError, ValueError) as exc:
            raise ValueError("X and y must contain numeric values") from exc

        if features.ndim != 2:
            raise ValueError("X must be a two-dimensional array")
        if features.shape[0] == 0 or features.shape[1] == 0:
            raise ValueError("X must contain at least one row and one feature")
        if target.ndim == 2 and target.shape[1] == 1:
            target = target.reshape(-1)
        if target.ndim != 1:
            raise ValueError("y must be one-dimensional or a single-column array")
        if target.shape[0] != features.shape[0]:
            raise ValueError("X and y must contain the same number of samples")
        if not np.isfinite(features).all() or not np.isfinite(target).all():
            raise ValueError("X and y must contain only finite values")
        unique = np.unique(target)
        if not np.isin(unique, [0.0, 1.0]).all():
            raise ValueError("y must contain only binary labels 0 and 1")
        if unique.size != 2:
            raise ValueError("y must contain both classes 0 and 1")

        return _TrainingData(features=features, target=target)

    @staticmethod
    def _prepare_features(X: ArrayLike, expected_features: int) -> FloatArray:
        try:
            features = np.asarray(X, dtype=np.float64)
        except (TypeError, ValueError) as exc:
            raise ValueError("X must contain numeric values") from exc
        if features.ndim != 2:
            raise ValueError("X must be a two-dimensional array")
        if features.shape[0] == 0:
            raise ValueError("X must contain at least one sample")
        if features.shape[1] != expected_features:
            raise ValueError(f"X has {features.shape[1]} features; expected {expected_features}")
        if not np.isfinite(features).all():
            raise ValueError("X must contain only finite values")
        return features

    def _loss_and_gradients(
        self,
        X: FloatArray,
        y: FloatArray,
        weights: FloatArray,
        bias: float,
    ) -> tuple[float, FloatArray, float]:
        """Return objective, weight gradient, and intercept gradient."""
        logits = X @ weights + bias
        probabilities = self._sigmoid(logits)
        sample_count = X.shape[0]

        # log(1 + exp(z)) - y*z is stable for large positive or negative z.
        data_loss = float(np.mean(np.logaddexp(0.0, logits) - y * logits))
        penalty = 0.5 * self.l2 * float(weights @ weights)
        errors = probabilities - y
        weight_gradient = (X.T @ errors) / sample_count + self.l2 * weights
        bias_gradient = float(np.mean(errors)) if self.fit_intercept else 0.0
        return data_loss + penalty, weight_gradient, bias_gradient

    def fit(
        self,
        X: ArrayLike,
        y: ArrayLike,
        *,
        progress_callback: Any = None,
    ) -> LogisticRegressionScratch:
        """Fit using full-batch gradient descent and optionally report epoch progress."""
        training = self._prepare_training_data(X, y)
        features, target = training.features, training.target
        feature_count = features.shape[1]

        weights = np.zeros(feature_count, dtype=np.float64)
        bias = 0.0
        history: list[float] = []

        loss, weight_gradient, bias_gradient = self._loss_and_gradients(
            features, target, weights, bias
        )
        history.append(loss)

        # Evaluate loss and gradients once per epoch by reusing the post-update pass.
        report_every = max(1, self.epochs // 10)
        for epoch in range(self.epochs):
            weights -= self.learning_rate * weight_gradient
            if self.fit_intercept:
                bias -= self.learning_rate * bias_gradient
            loss, weight_gradient, bias_gradient = self._loss_and_gradients(
                features, target, weights, bias
            )
            history.append(loss)
            if progress_callback is not None and (
                (epoch + 1) % report_every == 0 or epoch + 1 == self.epochs
            ):
                progress_callback(epoch + 1, self.epochs)

        if not np.isfinite(weights).all() or not np.isfinite(bias):
            raise FloatingPointError(
                "Training diverged; reduce learning_rate or scale the input features"
            )
        if not np.isfinite(history).all():
            raise FloatingPointError(
                "Loss became non-finite; reduce learning_rate or scale the input features"
            )

        self.coef_ = weights.copy()
        self.intercept_ = float(bias)
        self.classes_ = np.array([0, 1], dtype=np.int64)
        self.loss_history_ = history
        self.n_iter_ = self.epochs
        self.n_features_in_ = feature_count
        self.is_fitted_ = True
        return self

    def _check_is_fitted(self) -> tuple[FloatArray, float, int]:
        if not self.is_fitted_ or self.coef_ is None or self.intercept_ is None:
            raise RuntimeError("This LogisticRegressionScratch instance is not fitted yet")
        if self.n_features_in_ is None:
            raise RuntimeError("Fitted model is missing its feature-count metadata")
        return self.coef_, self.intercept_, self.n_features_in_

    def decision_function(self, X: ArrayLike) -> FloatArray:
        """Return the linear scores (logits) for each sample."""
        weights, bias, feature_count = self._check_is_fitted()
        features = self._prepare_features(X, feature_count)
        return features @ weights + bias

    def predict_proba(self, X: ArrayLike) -> FloatArray:
        """Return an ``(n_samples, 2)`` array with P(class 0), P(class 1)."""
        positive_probability = self._sigmoid(self.decision_function(X))
        return np.column_stack((1.0 - positive_probability, positive_probability))

    def predict(self, X: ArrayLike) -> NDArray[np.int64]:
        """Predict binary labels using the configured probability threshold."""
        positive_probability = self.predict_proba(X)[:, 1]
        return (positive_probability >= self.threshold).astype(np.int64)
