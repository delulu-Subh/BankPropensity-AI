import numpy as np
import pytest

from bankpropensity.models import LogisticRegressionScratch


def _separable_data():
    X = np.array(
        [
            [-3.0, -2.0],
            [-2.0, -1.0],
            [-1.5, -2.5],
            [-1.0, -1.0],
            [1.0, 1.0],
            [1.5, 2.5],
            [2.0, 1.0],
            [3.0, 2.0],
        ]
    )
    y = np.array([0, 0, 0, 0, 1, 1, 1, 1])
    return X, y


def test_sigmoid_is_stable_for_large_logits():
    actual = LogisticRegressionScratch._sigmoid(np.array([-1000.0, 0.0, 1000.0]))

    assert np.all(np.isfinite(actual))
    assert actual[0] == pytest.approx(0.0)
    assert actual[1] == pytest.approx(0.5)
    assert actual[2] == pytest.approx(1.0)


def test_fit_learns_separable_binary_data_and_returns_self():
    X, y = _separable_data()

    model = LogisticRegressionScratch(
        learning_rate=0.1,
        epochs=2_000,
    )

    returned = model.fit(X, y)

    assert returned is model
    assert np.array_equal(model.predict(X), y)
    assert model.n_iter_ == 2_000
    assert len(model.loss_history_) == 2_001
    assert model.loss_history_[-1] < model.loss_history_[0]


def test_predict_proba_has_two_columns_that_sum_to_one():
    X, y = _separable_data()

    model = LogisticRegressionScratch(
        learning_rate=0.1,
        epochs=500,
    ).fit(X, y)

    probabilities = model.predict_proba(X)

    assert probabilities.shape == (len(y), 2)
    assert np.all(probabilities >= 0.0)
    assert np.all(probabilities <= 1.0)

    np.testing.assert_allclose(
        probabilities.sum(axis=1),
        1.0,
    )


def test_threshold_changes_classification_decisions():
    X, y = _separable_data()

    model = LogisticRegressionScratch(
        learning_rate=0.1,
        epochs=500,
    ).fit(X, y)

    low_threshold = model.predict(X)

    model.threshold = 0.99

    high_threshold = model.predict(X)

    assert np.sum(high_threshold) <= np.sum(low_threshold)


def test_l2_regularisation_shrinks_coefficients():
    X, y = _separable_data()

    plain = LogisticRegressionScratch(
        learning_rate=0.1,
        epochs=1_000,
        l2=0.0,
    ).fit(X, y)

    regularised = LogisticRegressionScratch(
        learning_rate=0.1,
        epochs=1_000,
        l2=2.0,
    ).fit(X, y)

    # coef_ is optional in the estimator's type definition.
    # A fitted model must have coefficients, so assert this explicitly.
    plain_coefficients = plain.coef_
    regularised_coefficients = regularised.coef_

    assert plain_coefficients is not None
    assert regularised_coefficients is not None

    assert np.linalg.norm(regularised_coefficients) < np.linalg.norm(plain_coefficients)


def test_gradient_matches_finite_difference_approximation():
    X = np.array(
        [
            [0.2, -0.4],
            [1.0, 0.5],
            [-0.3, 0.8],
        ],
        dtype=float,
    )

    y = np.array([0.0, 1.0, 0.0])
    weights = np.array([0.15, -0.25], dtype=float)
    bias = 0.1

    model = LogisticRegressionScratch(l2=0.3)

    (
        _,
        analytical_gradient,
        analytical_bias_gradient,
    ) = model._loss_and_gradients(X, y, weights, bias)

    epsilon = 1e-6

    numerical_gradient = np.empty_like(weights)

    for index in range(weights.size):
        plus = weights.copy()
        minus = weights.copy()

        plus[index] += epsilon
        minus[index] -= epsilon

        loss_plus = model._loss_and_gradients(X, y, plus, bias)[0]

        loss_minus = model._loss_and_gradients(X, y, minus, bias)[0]

        numerical_gradient[index] = (loss_plus - loss_minus) / (2.0 * epsilon)

    loss_plus = model._loss_and_gradients(
        X,
        y,
        weights,
        bias + epsilon,
    )[0]

    loss_minus = model._loss_and_gradients(
        X,
        y,
        weights,
        bias - epsilon,
    )[0]

    numerical_bias_gradient = (loss_plus - loss_minus) / (2.0 * epsilon)

    np.testing.assert_allclose(
        analytical_gradient,
        numerical_gradient,
        rtol=1e-5,
        atol=1e-7,
    )

    assert analytical_bias_gradient == pytest.approx(
        numerical_bias_gradient,
        rel=1e-5,
        abs=1e-7,
    )


def test_fit_rejects_non_binary_or_single_class_target():
    model = LogisticRegressionScratch()

    X = np.array(
        [
            [0.0],
            [1.0],
            [2.0],
        ]
    )

    with pytest.raises(ValueError, match="both classes"):
        model.fit(X, np.array([0, 0, 0]))

    with pytest.raises(ValueError, match="binary labels"):
        model.fit(X, np.array([0, 1, 2]))


@pytest.mark.parametrize(
    ("X", "y", "message"),
    [
        (
            np.array([1.0, 2.0]),
            np.array([0, 1]),
            "two-dimensional",
        ),
        (
            np.array([[1.0], [2.0]]),
            np.array([0]),
            "same number of samples",
        ),
        (
            np.array([[1.0], [np.nan]]),
            np.array([0, 1]),
            "finite values",
        ),
    ],
)
def test_fit_rejects_invalid_training_data(X, y, message):
    with pytest.raises(ValueError, match=message):
        LogisticRegressionScratch().fit(X, y)


def test_prediction_before_fit_is_rejected():
    with pytest.raises(RuntimeError, match="not fitted"):
        LogisticRegressionScratch().predict([[0.0]])


def test_prediction_rejects_wrong_feature_count():
    X, y = _separable_data()

    model = LogisticRegressionScratch(epochs=10).fit(X, y)

    with pytest.raises(ValueError, match="expected 2"):
        model.predict([[1.0]])


def test_constructor_validates_hyperparameters():
    with pytest.raises(ValueError, match="learning_rate"):
        LogisticRegressionScratch(learning_rate=0)

    with pytest.raises(ValueError, match="epochs"):
        LogisticRegressionScratch(epochs=0)

    with pytest.raises(ValueError, match="l2"):
        LogisticRegressionScratch(l2=-1)

    with pytest.raises(ValueError, match="threshold"):
        LogisticRegressionScratch(threshold=1.5)



def test_fit_reports_progress_during_long_training():
    X, y = _separable_data()
    progress = []
    model = LogisticRegressionScratch(learning_rate=0.1, epochs=200)

    model.fit(X, y, progress_callback=lambda completed, total: progress.append((completed, total)))

    assert progress
    assert progress[-1] == (200, 200)
    assert all(total == 200 for _, total in progress)
    assert [completed for completed, _ in progress] == sorted(
        completed for completed, _ in progress
    )
