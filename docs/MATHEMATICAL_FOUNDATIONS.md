# Mathematical foundations — logistic regression

For a binary target \(y_i \in \{0,1\}\), a feature vector \(x_i\), weights \(w\), and intercept \(b\), logistic regression first computes a linear score:

\[
z_i = x_i^T w + b
\]

It maps that score to a probability with the sigmoid function:

\[
\hat p_i = \sigma(z_i) = \frac{1}{1 + e^{-z_i}}
\]

The log-odds are linear in the input features:

\[
\log\left(\frac{\hat p_i}{1-\hat p_i}\right) = x_i^T w + b
\]

## Objective function

The implementation minimises mean binary cross-entropy plus an optional L2 penalty on the weights:

\[
J(w,b) = \frac{1}{m}\sum_{i=1}^{m}
\left[\log(1+e^{z_i}) - y_i z_i\right]
+ \frac{\lambda}{2}\lVert w\rVert_2^2
\]

The intercept is not regularised.

## Gradients

Let \(\hat p = \sigma(Xw+b)\). The gradients are:

\[
\nabla_w J = \frac{1}{m}X^T(\hat p-y) + \lambda w
\]

\[
\frac{\partial J}{\partial b} = \frac{1}{m}\sum_{i=1}^{m}(\hat p_i-y_i)
\]

Full-batch gradient descent updates the parameters as follows:

\[
w \leftarrow w - \alpha\nabla_w J, \qquad
b \leftarrow b - \alpha\frac{\partial J}{\partial b}
\]

where \(\alpha\) is the learning rate.

## Numerical stability

The implementation evaluates binary cross-entropy as \(\log(1+e^z)-yz\), using NumPy's `logaddexp`, and computes the sigmoid in separate positive- and negative-logit branches. These choices avoid common overflow problems from directly evaluating `exp(z)` for large-magnitude scores.

## Interpretation cautions

A coefficient describes a change in log-odds per one-unit feature change, holding other included features constant. The quantity \(e^{w_j}\) is the corresponding odds ratio for a one-unit change. This is an associational model, not evidence that a feature causes subscription. Interpretation also depends on feature scaling, encoding, reference categories, sampling, and model specification.
