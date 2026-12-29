"""Privacy-preserving descriptive profiling for uploaded tabular datasets."""

from __future__ import annotations

import math
import re
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import chi2_contingency

from bankpropensity.data.association_rules import mine_association_rules
from bankpropensity.data.association_rules import mine_association_rules
from bankpropensity.data.automl import (
    build_automl_assessment,
    is_explicit_target_field_name,
    is_post_call_duration,
    is_secondary_outcome_candidate,
)
from bankpropensity.data.column_detection import (
    infer_boolean_columns,
    infer_date_columns,
    infer_identifier_columns,
    infer_numeric_columns,
    is_sensitive_column_name,
    is_text_like,
    normalize_boolean_series,
)
from bankpropensity.data.dates import (
    date_value_to_epoch_days,
    epoch_days_to_iso,
    is_ambiguous_date_value,
)
from bankpropensity.data.text_analysis import summarize_text_columns

SENSITIVE_PATTERN = re.compile(
    r"(?:^|[_\W])(age|gender|sex|race|ethnicity|religion|caste|disability|"
    r"nationality|marital|pregnancy|health|dob|birth|date_of_birth)(?:$|[_\W])",
    re.I,
)
PROFILE_SAMPLE_ROWS = 5_000
PROFILE_SAMPLE_SEED = 23
MIN_SEGMENT_ROWS = 20
POST_OUTCOME_TERMS = {
    "call_duration",
    "result_after_call",
    "duration_after_call",
    "time_on_call",
}


def _json_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (float, np.floating)) and not math.isfinite(float(value)):
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, (pd.Timestamp,)):
        return value.isoformat()
    return str(value) if not isinstance(value, (str, int, float, bool)) else value


def _finite_numeric(series: pd.Series) -> pd.Series:
    """Coerce a series to finite numeric values without mutating the source."""
    source = (
        series.astype("string")
        .str.strip()
        .str.replace(r"^[£$€₹]\s*", "", regex=True)
        .str.replace(",", "", regex=False)
        .str.replace("%", "", regex=False)
    )
    numeric = pd.to_numeric(source, errors="coerce")
    return numeric.replace([np.inf, -np.inf], np.nan).dropna()


def _metric_semantic(column_name: str) -> str:
    """Infer a conservative business-metric family from a field name only."""
    tokens = set(re.split(r"[^a-z0-9]+", column_name.lower()))
    if tokens & {
        "rate",
        "ratio",
        "percent",
        "percentage",
        "pct",
        "probability",
        "score",
        "margin",
    }:
        return "rate_or_score"
    if tokens & {
        "amount",
        "balance",
        "revenue",
        "sales",
        "spend",
        "price",
        "cost",
        "fee",
        "profit",
        "income",
        "payment",
        "premium",
        "salary",
        "value",
        "turnover",
        "budget",
    }:
        return "amount_or_value"
    if tokens & {
        "count",
        "quantity",
        "qty",
        "units",
        "transactions",
        "transaction_count",
        "visits",
        "orders",
        "items",
        "volume",
        "frequency",
    }:
        return "count_or_volume"
    if tokens & {"tenure", "duration", "days", "months", "years", "age"}:
        return "time_or_tenure"
    return "generic_numeric"


def _numeric_summary(series: pd.Series, sample: pd.Series) -> dict[str, Any] | None:
    """Calculate exact basic totals and bounded-sample distribution diagnostics."""
    finite = _finite_numeric(series)
    sampled = _finite_numeric(sample)
    if finite.empty:
        return None

    quantiles = sampled.quantile([0.05, 0.25, 0.50, 0.75, 0.95]) if not sampled.empty else {}
    q1 = float(quantiles.loc[0.25]) if len(sampled) else None
    q3 = float(quantiles.loc[0.75]) if len(sampled) else None
    iqr = q3 - q1 if q1 is not None and q3 is not None else None
    if iqr is not None and iqr > 0:
        lower_bound = q1 - 1.5 * iqr
        upper_bound = q3 + 1.5 * iqr
        outlier_pct = float(
            ((sampled < lower_bound) | (sampled > upper_bound)).mean() * 100.0
        )
    else:
        outlier_pct = 0.0

    mean_value = float(finite.mean())
    std_value = float(finite.std()) if len(finite) > 1 else 0.0
    cv_pct = (
        abs(std_value / mean_value) * 100.0
        if abs(mean_value) > 1e-12
        else None
    )
    skewness = (
        float(sampled.skew())
        if len(sampled) >= 3 and int(sampled.nunique()) >= 3
        else None
    )
    return {
        "mean": _json_value(mean_value),
        "std": _json_value(std_value),
        "min": _json_value(float(finite.min())),
        "median": _json_value(float(finite.median())),
        "max": _json_value(float(finite.max())),
        "p05": _json_value(float(quantiles.loc[0.05])) if len(sampled) else None,
        "q1": _json_value(q1),
        "q3": _json_value(q3),
        "p95": _json_value(float(quantiles.loc[0.95])) if len(sampled) else None,
        "skewness": _json_value(skewness),
        "iqr_outlier_pct": round(outlier_pct, 2),
        "zero_pct": round(float(finite.eq(0).mean()) * 100.0, 2),
        "negative_pct": round(float(finite.lt(0).mean()) * 100.0, 2),
        "coefficient_of_variation_pct": _json_value(
            round(cv_pct, 2) if cv_pct is not None else None
        ),
        "distribution_sample_rows": int(len(sampled)),
    }


def _category_summary(series: pd.Series) -> dict[str, Any]:
    """Summarize category concentration without storing category labels."""
    values = series.dropna().astype("string")
    counts = values.value_counts(dropna=True)
    total = int(counts.sum())
    category_count = int(len(counts))
    if total == 0 or category_count == 0:
        return {
            "category_count": 0,
            "dominant_share_pct": None,
            "rare_category_count": 0,
            "rare_record_pct": 0.0,
            "entropy_bits": None,
            "normalized_entropy_pct": None,
        }

    proportions = counts.to_numpy(dtype=float) / total
    entropy = float(-(proportions * np.log2(proportions)).sum())
    maximum_entropy = math.log2(category_count) if category_count > 1 else 0.0
    rare_threshold = max(5, int(math.ceil(total * 0.01)))
    rare = counts[counts < rare_threshold]
    rare_records = int(rare.sum())
    return {
        "category_count": category_count,
        "dominant_share_pct": round(float(counts.iloc[0]) / total * 100.0, 2),
        "rare_category_count": int(len(rare)),
        "rare_record_pct": round(rare_records / total * 100.0, 2),
        "entropy_bits": round(entropy, 4),
        "normalized_entropy_pct": (
            round(entropy / maximum_entropy * 100.0, 2)
            if maximum_entropy > 0
            else 0.0
        ),
    }


def _date_summary(parsed_dates: pd.Series) -> dict[str, Any] | None:
    """Summarize temporal coverage while preserving the safe scalar date parser."""
    valid = parsed_dates.dropna().astype(float)
    if valid.empty:
        return None
    values = valid.to_numpy(dtype=float)
    differences = np.diff(values)
    return {
        "start": epoch_days_to_iso(float(np.min(values))),
        "end": epoch_days_to_iso(float(np.max(values))),
        "span_days": round(float(np.max(values) - np.min(values)), 2),
        "unique_dates": int(valid.nunique()),
        "duplicate_date_pct": round(
            max(0.0, (len(valid) - int(valid.nunique())) / len(valid) * 100.0),
            2,
        ),
        "in_order_pct": (
            round(float(np.mean(differences >= 0)) * 100.0, 2)
            if len(differences)
            else 100.0
        ),
    }


def _insight(
    category: str,
    severity: str,
    title: str,
    detail: str,
    recommendation: str,
    evidence: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "category": category,
        "severity": severity,
        "title": title,
        "detail": detail,
        "evidence": evidence or [],
        "recommendation": recommendation,
    }


def _build_dataset_insights(
    frame: pd.DataFrame,
    columns: list[dict[str, Any]],
    numeric_columns: list[Any],
    categorical_columns: list[Any],
    row_count: int,
    analysis_sample: pd.DataFrame,
) -> list[dict[str, Any]]:
    """Generate fast descriptive and business-readable findings, not model predictions."""
    findings: list[dict[str, Any]] = []
    by_name = {str(item["name"]): item for item in columns}

    high_missing = sorted(
        (
            item
            for item in columns
            if item["missing_pct"] >= 10
            and not item["sensitive"]
            and not item["identifier_like"]
        ),
        key=lambda item: item["missing_pct"],
        reverse=True,
    )
    for item in high_missing[:2]:
        findings.append(
            _insight(
                "Data quality",
                "warning" if item["missing_pct"] >= 25 else "info",
                f"Missing values are concentrated in {item['name']}",
                (
                    f"{item['missing']:,} of {row_count:,} rows "
                    f"({item['missing_pct']:.1f}%) have no value for this field."
                ),
                (
                    "Check whether missingness reflects an optional workflow, a collection "
                    "problem, or a meaningful business state before choosing an imputation rule."
                ),
                [f"Field: {item['name']}", f"Missing: {item['missing_pct']:.1f}%"],
            )
        )

    for item in columns:
        if item["sensitive"] or item["identifier_like"]:
            continue
        name = str(item["name"])
        semantic = item.get("semantic_type", "generic_numeric")
        summary = item.get("summary")
        if item["dtype"] in {"int64", "int32", "float64", "float32"} or (
            name in {str(value) for value in numeric_columns}
        ):
            if not isinstance(summary, dict):
                continue
            skewness = summary.get("skewness")
            outlier_pct = float(summary.get("iqr_outlier_pct") or 0.0)
            zero_pct = float(summary.get("zero_pct") or 0.0)
            negative_pct = float(summary.get("negative_pct") or 0.0)
            if skewness is not None and abs(float(skewness)) >= 1.5 and outlier_pct >= 2.0:
                direction = "right" if float(skewness) > 0 else "left"
                findings.append(
                    _insight(
                        "Distribution",
                        "info",
                        f"{name} has a long-tailed distribution",
                        (
                            f"The sampled values are strongly {direction}-skewed "
                            f"(skewness {float(skewness):.2f}); {outlier_pct:.1f}% fall "
                            "outside the 1.5×IQR reference bounds."
                        ),
                        (
                            "Use medians and percentiles alongside averages. Review extreme "
                            "records before applying transformations or outlier treatment."
                        ),
                        [
                            f"Median: {summary.get('median')}",
                            f"95th percentile: {summary.get('p95')}",
                            f"IQR outlier share: {outlier_pct:.1f}%",
                        ],
                    )
                )
            if semantic == "amount_or_value" and negative_pct >= 1.0:
                findings.append(
                    _insight(
                        "Business metric",
                        "warning",
                        f"Negative values appear in {name}",
                        (
                            f"{negative_pct:.1f}% of finite values are below zero. "
                            "Negative balances, credits, reversals or refunds may be valid, "
                            "so this is a reconciliation check rather than an error verdict."
                        ),
                        (
                            "Confirm the sign convention and whether negative entries represent "
                            "refunds, reversals, liabilities or invalid records."
                        ),
                        [f"Negative values: {negative_pct:.1f}%"],
                    )
                )
            if semantic in {"amount_or_value", "count_or_volume"} and zero_pct >= 20.0:
                findings.append(
                    _insight(
                        "Business metric",
                        "info",
                        f"{name} contains many zero values",
                        (
                            f"{zero_pct:.1f}% of finite values are exactly zero. "
                            "This may represent genuine inactivity, a valid zero outcome, "
                            "or a missing-event convention."
                        ),
                        (
                            "Check whether zero means 'none', 'not measured' or 'not applicable'; "
                            "do not replace zeros with missing values without domain evidence."
                        ),
                        [f"Zero values: {zero_pct:.1f}%"],
                    )
                )
            if semantic == "rate_or_score":
                minimum = summary.get("min")
                maximum = summary.get("max")
                if minimum is not None and maximum is not None and (
                    float(minimum) < 0.0 or float(maximum) > 100.0
                ):
                    findings.append(
                        _insight(
                            "Business metric",
                            "warning",
                            f"Check the scale of {name}",
                            (
                                f"Values range from {float(minimum):.3g} to "
                                f"{float(maximum):.3g}, outside the common 0–100 percentage "
                                "range. Scores and ratios can use other valid scales."
                            ),
                            (
                                "Confirm whether this field is a fraction, percentage, "
                                "standardized score or another measure before interpreting it."
                            ),
                            [f"Observed range: {minimum} to {maximum}"],
                        )
                    )

        elif item["dtype"] not in {"boolean", "date"} and item.get("category_summary"):
            category = item["category_summary"]
            dominant_share = category.get("dominant_share_pct")
            if (
                category.get("category_count", 0) >= 2
                and dominant_share is not None
                and float(dominant_share) >= 85.0
            ):
                findings.append(
                    _insight(
                        "Category mix",
                        "info",
                        f"{name} is concentrated in one category",
                        (
                            f"The most common category accounts for {float(dominant_share):.1f}% "
                            "of non-missing records. Category labels are withheld from the "
                            "profile summary."
                        ),
                        (
                            "Check whether this reflects the true population mix, a narrow "
                            "sampling frame or a coding/default-value issue."
                        ),
                        [f"Dominant category share: {float(dominant_share):.1f}%"],
                    )
                )
            if (
                category.get("rare_category_count", 0) > 0
                and float(category.get("rare_record_pct") or 0.0) >= 5.0
            ):
                findings.append(
                    _insight(
                        "Category mix",
                        "info",
                        f"{name} has a long tail of rare categories",
                        (
                            f"{category['rare_category_count']} categories each have fewer "
                            "than 1% (or five) records and together account for "
                            f"{category['rare_record_pct']:.1f}% of non-missing values."
                        ),
                        (
                            "Review spelling variants and rare groups. Combine categories only "
                            "when they are semantically equivalent."
                        ),
                        [
                            f"Distinct categories: {category['category_count']}",
                            f"Records in rare categories: {category['rare_record_pct']:.1f}%",
                        ],
                    )
                )

    for item in columns:
        if item["sensitive"] or item["identifier_like"] or not item.get("date_summary"):
            continue
        temporal = item["date_summary"]
        if temporal.get("span_days", 0) >= 30:
            findings.append(
                _insight(
                    "Time coverage",
                    "info",
                    f"{item['name']} spans multiple time periods",
                    (
                        f"Valid values run from {temporal['start']} to {temporal['end']} "
                        f"({temporal['span_days']:.0f} days across "
                        f"{temporal['unique_dates']:,} distinct date/time values)."
                    ),
                    (
                        "For trend or forecasting work, choose the business reporting cadence "
                        "and inspect missing periods before interpreting changes over time."
                    ),
                    [
                        f"Coverage: {temporal['start']} to {temporal['end']}",
                        f"Distinct values: {temporal['unique_dates']:,}",
                    ],
                )
            )
        if temporal.get("in_order_pct", 100.0) < 90.0:
            findings.append(
                _insight(
                    "Time coverage",
                    "warning",
                    f"Rows are not ordered by {item['name']}",
                    (
                        f"Only {temporal['in_order_pct']:.1f}% of adjacent valid date values "
                        "are non-decreasing in the file's current row order."
                    ),
                    (
                        "Sort by the date field before sequence-based analysis. "
                        "The profiler does not reorder or alter the uploaded data."
                    ),
                    [f"Non-decreasing adjacent pairs: {temporal['in_order_pct']:.1f}%"],
                )
            )
        if temporal.get("duplicate_date_pct", 0.0) >= 10.0:
            findings.append(
                _insight(
                    "Time coverage",
                    "info",
                    f"{item['name']} repeats across records",
                    (
                        f"{temporal['duplicate_date_pct']:.1f}% of valid date/time entries "
                        "repeat. Multiple transactions or events per period may be expected."
                    ),
                    (
                        "Aggregate by day, week or month only after deciding whether the "
                        "business measure should be summed, averaged or sampled as the last value."
                    ),
                    [f"Repeated timestamp share: {temporal['duplicate_date_pct']:.1f}%"],
                )
            )

    # Numeric values stored as text remain text in the source frame, but can still
    # be interpreted and summarized as numeric without mutating the uploaded data.
    numeric_text_candidates = list(dict.fromkeys(
        [*categorical_columns, *numeric_columns]
    ))
    for column in numeric_text_candidates:
        if pd.api.types.is_numeric_dtype(frame[column].dtype):
            continue
        name = str(column)
        item = by_name.get(name, {})
        metric_semantic = _metric_semantic(name)
        if item.get("sensitive") or item.get("date_like"):
            continue
        if item.get("identifier_like") and metric_semantic == "generic_numeric":
            continue
        raw = analysis_sample[column].dropna()
        if len(raw) < 20:
            continue
        numeric_source = (
            raw.astype("string")
            .str.strip()
            .str.replace(r"^[£$€₹]\s*", "", regex=True)
            .str.replace(",", "", regex=False)
            .str.replace("%", "", regex=False)
        )
        converted = pd.to_numeric(numeric_source, errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
        numeric_share = float(converted.notna().mean() * 100.0)
        if numeric_share >= 95.0 and int(converted.nunique(dropna=True)) >= 3:
            findings.append(
                _insight(
                    "Schema interpretation",
                    "warning",
                    f"{name} appears numeric but is stored as text",
                    (
                        f"{numeric_share:.1f}% of sampled non-empty values can be interpreted "
                        "as numbers. The source cells remain text, but the values are eligible "
                        "for numeric analysis without rewriting the upload."
                    ),
                    (
                        "Confirm separators, decimal conventions, and units before interpreting "
                        "the field as a business measure."
                    ),
                    [f"Numeric-looking sample: {numeric_share:.1f}%"],
                )
            )

    # Pairwise associations are bounded to a small, privacy-screened feature set.
    safe_numeric = [
        str(column)
        for column in numeric_columns
        if str(column) in by_name
        and not by_name[str(column)]["sensitive"]
        and not by_name[str(column)]["identifier_like"]
        and not by_name[str(column)]["date_like"]
        and by_name[str(column)]["unique"] >= 3
    ]
    safe_numeric = safe_numeric[:16]
    if len(safe_numeric) >= 2 and len(analysis_sample) >= 30:
        sample_values = pd.DataFrame(index=analysis_sample.index)
        for name in safe_numeric:
            source = (
                analysis_sample[name].astype("string")
                .str.strip()
                .str.replace(r"^[£$€₹]\s*", "", regex=True)
                .str.replace(",", "", regex=False)
                .str.replace("%", "", regex=False)
            )
            sample_values[name] = pd.to_numeric(source, errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            )
        correlations = sample_values.corr(min_periods=30)
        pairs: list[tuple[float, str, str, float]] = []
        for left_index, left in enumerate(safe_numeric):
            for right in safe_numeric[left_index + 1 :]:
                correlation = correlations.loc[left, right]
                if pd.notna(correlation) and abs(float(correlation)) >= 0.85:
                    pairs.append((abs(float(correlation)), left, right, float(correlation)))
        pairs.sort(reverse=True)
        for _, left, right, correlation in pairs[:3]:
            direction = "positive" if correlation > 0 else "negative"
            findings.append(
                _insight(
                    "Relationships",
                    "info",
                    f"{left} and {right} move closely together",
                    (
                        f"The sampled Pearson correlation is {correlation:.2f}, a strong "
                        f"{direction} linear association across up to "
                        f"{len(analysis_sample):,} rows."
                    ),
                    (
                        "Check whether the fields measure overlapping concepts or one is "
                        "derived from the other. Association does not establish causation."
                    ),
                    [f"Pearson r: {correlation:.2f}", f"Fields: {left}, {right}"],
                )
            )

    # Compare low-cardinality categorical fields using bias-corrected Cramer's V.
    # Category values are never written to findings, and sparse tables are skipped.
    safe_categorical = [
        str(column)
        for column in [*categorical_columns, *[
            name for name in by_name if by_name[name].get("dtype") == "boolean"
        ]]
        if str(column) in by_name
        and not by_name[str(column)]["sensitive"]
        and not by_name[str(column)]["identifier_like"]
        and not by_name[str(column)]["date_like"]
        and not is_explicit_target_field_name(str(column))
        and 2 <= by_name[str(column)]["unique"] <= 8
    ]
    safe_categorical = list(dict.fromkeys(safe_categorical))[:10]
    categorical_pairs: list[tuple[float, str, str, int]] = []
    if len(safe_categorical) >= 2 and len(analysis_sample) >= 50:
        for left_index, left in enumerate(safe_categorical):
            for right in safe_categorical[left_index + 1 :]:
                complete = analysis_sample[[left, right]].dropna()
                if len(complete) < 50:
                    continue
                contingency = pd.crosstab(complete[left], complete[right])
                row_count, column_count = contingency.shape
                total = int(contingency.to_numpy().sum())
                if row_count < 2 or column_count < 2 or total < 50:
                    continue
                if bool((contingency.sum(axis=0) < 5).any()) or bool(
                    (contingency.sum(axis=1) < 5).any()
                ):
                    continue
                try:
                    chi_square, _p_value, _degrees, expected = chi2_contingency(
                        contingency.to_numpy(), correction=False
                    )
                except ValueError:
                    continue
                if not np.isfinite(chi_square) or (expected < 1.0).any():
                    continue
                phi_squared = float(chi_square) / total
                rows_adjusted = row_count - ((row_count - 1) ** 2) / (total - 1)
                columns_adjusted = column_count - (
                    (column_count - 1) ** 2
                ) / (total - 1)
                phi_adjusted = max(
                    0.0,
                    phi_squared
                    - ((row_count - 1) * (column_count - 1)) / (total - 1),
                )
                denominator = min(rows_adjusted - 1, columns_adjusted - 1)
                if denominator <= 0:
                    continue
                cramers_v = math.sqrt(phi_adjusted / denominator)
                if cramers_v >= 0.25:
                    categorical_pairs.append((cramers_v, left, right, total))
    categorical_pairs.sort(reverse=True)
    for cramers_v, left, right, total in categorical_pairs[:3]:
        strength = (
            "strong" if cramers_v >= 0.5 else "moderate"
        )
        findings.append(
            _insight(
                "Relationships",
                "info",
                f"{left} and {right} show a categorical association",
                (
                    f"The bias-corrected Cramer's V is {cramers_v:.2f} across "
                    f"{total:,} complete sampled records, indicating a {strength} "
                    "association between the two fields."
                ),
                (
                    "Inspect the category mix and consider whether these fields encode "
                    "overlapping information. This is descriptive association, not proof "
                    "of causation or a rule that applies to every subgroup."
                ),
                [
                    f"Bias-corrected Cramer's V: {cramers_v:.2f}",
                    f"Complete records: {total:,}",
                ],
            )
        )

    # Compare numeric medians across a few low-cardinality groups. No category labels
    # are stored in the finding, and tiny groups are excluded.
    candidate_groups = [
        str(column)
        for column in categorical_columns
        if str(column) in by_name
        and not by_name[str(column)]["sensitive"]
        and not by_name[str(column)]["identifier_like"]
        and 2 <= by_name[str(column)]["unique"] <= 8
    ][:6]
    metric_columns = [
        name
        for name in safe_numeric
        if by_name[name].get("semantic_type") != "generic_numeric"
    ]
    metric_columns = metric_columns[:6] or safe_numeric[:4]
    numeric_analysis = pd.DataFrame(index=analysis_sample.index)
    for metric_column in safe_numeric:
        numeric_analysis[metric_column] = _finite_numeric(analysis_sample[metric_column])
    segment_findings = 0
    for group_column in candidate_groups:
        for metric_column in metric_columns:
            grouped = pd.DataFrame(
                {
                    group_column: analysis_sample[group_column],
                    metric_column: numeric_analysis[metric_column],
                }
            ).groupby(
                group_column,
                dropna=True,
                observed=True,
            )[metric_column].agg(["median", "count"])
            eligible = grouped[grouped["count"] >= MIN_SEGMENT_ROWS]["median"].dropna()
            if len(eligible) < 2:
                continue
            low = float(eligible.min())
            high = float(eligible.max())
            midpoint = float(eligible.abs().median())
            spread_pct = (
                (high - low) / max(midpoint, 1e-9) * 100.0
            )
            ratio = (
                high / low
                if low > 0 and high > 0
                else None
            )
            if spread_pct < 75.0 and (ratio is None or ratio < 1.8):
                continue
            detail = (
                f"Median {metric_column} spans {low:.3g} to {high:.3g} across "
                f"{len(eligible)} groups defined by {group_column}; each included group "
                f"has at least {MIN_SEGMENT_ROWS} sampled records."
            )
            findings.append(
                _insight(
                    "Segment comparison",
                    "info",
                    f"{metric_column} varies across {group_column} groups",
                    detail,
                    (
                        "Investigate whether this difference reflects customer or operational "
                        "mix. This is descriptive segmentation, not evidence that the group "
                        "attribute causes the metric difference."
                    ),
                    [
                        f"Median spread: {spread_pct:.1f}% of the median absolute level",
                        f"Groups compared: {len(eligible)}",
                    ],
                )
            )
            segment_findings += 1
            if segment_findings >= 3:
                break
        if segment_findings >= 3:
            break

    severity_order = {"critical": 0, "warning": 1, "info": 2}
    findings.sort(
        key=lambda item: (
            severity_order.get(str(item["severity"]), 3),
            item["category"],
            item["title"],
        )
    )
    return findings[:10]


def _binary_target_candidates(
    frame: pd.DataFrame,
    column_profiles: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Precompute valid binary targets and flag fields unsuitable for auto-selection."""
    profile_by_name = {
        str(item.get("name")): item
        for item in (column_profiles or [])
        if isinstance(item, dict)
    }
    candidates: list[dict[str, Any]] = []
    for column in frame.columns:
        series = frame[column]
        labels = series.astype("string").str.strip()
        valid_target = series.notna() & labels.notna() & labels.ne("")
        counts = labels.loc[valid_target].value_counts()
        valid_rows = int(valid_target.sum())
        if len(counts) == 2 and int(counts.min()) >= 10:
            profile = profile_by_name.get(str(column), {})
            manual_only_reasons = []
            if profile.get("sensitive"):
                manual_only_reasons.append("sensitive or protected attribute")
            if profile.get("identifier_like"):
                manual_only_reasons.append("identifier-like field")
            if profile.get("date_like"):
                manual_only_reasons.append("date field")
            missing_target_rows = int(len(series) - valid_rows)
            candidates.append(
                {
                    "name": str(column),
                    "classes": sorted(str(label) for label in counts.index.tolist()),
                    "minority_pct": round(
                        100.0 * float(counts.min()) / float(valid_rows), 2
                    ),
                    "rows_with_target": valid_rows,
                    "rows_without_target": missing_target_rows,
                    "target_coverage_pct": round(
                        100.0 * valid_rows / max(1, len(series)), 2
                    ),
                    "manual_only": bool(manual_only_reasons),
                    "manual_only_reasons": manual_only_reasons,
                }
            )
    return candidates


def _build_observations(
    columns: list[dict[str, Any]],
    binary_targets: list[dict[str, Any]],
    missing_total: int,
    duplicate_rows: int,
    row_count: int,
) -> list[dict[str, str]]:
    """Create quick, rule-based dataset observations using aggregate profile statistics."""
    observations: list[dict[str, str]] = []
    missing_columns = sorted(
        (item for item in columns if item["missing_pct"] >= 10),
        key=lambda item: item["missing_pct"],
        reverse=True,
    )
    if missing_total:
        if missing_columns:
            names = ", ".join(str(item["name"]) for item in missing_columns[:4])
            observations.append(
                {
                    "severity": "warning",
                    "title": "Missingness needs attention",
                    "detail": (
                        f"{missing_total:,} cells are missing. At least 10% of values are "
                        f"missing in: {names}. Review imputation and missingness patterns."
                    ),
                }
            )
        else:
            observations.append(
                {
                    "severity": "info",
                    "title": "Limited missingness detected",
                    "detail": (
                        f"{missing_total:,} cells are missing across the dataset; inspect "
                        "column-level rates before training."
                    ),
                }
            )
    if duplicate_rows:
        observations.append(
            {
                "severity": "warning",
                "title": "Repeated records detected",
                "detail": (
                    f"{duplicate_rows:,} exact duplicate rows were found "
                    f"({100.0 * duplicate_rows / max(1, row_count):.2f}% of records). "
                    "Check whether these are valid repeat observations."
                ),
            }
        )
    constant_columns = [str(item["name"]) for item in columns if item["unique"] <= 1]
    if constant_columns:
        observations.append(
            {
                "severity": "info",
                "title": "Constant fields add no signal",
                "detail": (
                    "These fields have no observed variation and are not useful predictors: "
                    + ", ".join(constant_columns[:5])
                    + (" and others" if len(constant_columns) > 5 else ".")
                ),
            }
        )
    date_parse_issues = [
        item for item in columns
        if (
            int(item.get("date_parse", {}).get("invalid", 0)) > 0
            or int(item.get("date_parse", {}).get("ambiguous", 0)) > 0
        )
    ]
    if date_parse_issues:
        details = ", ".join(
            (
                f"{item['name']} ({item['date_parse']['invalid']:,} invalid, "
                f"{item['date_parse']['ambiguous']:,} ambiguous)"
            )
            for item in date_parse_issues[:4]
        )
        observations.append(
            {
                "severity": "warning",
                "title": "Date parsing needs review",
                "detail": (
                    f"Review date fields with invalid or ambiguous values: {details}. "
                    "Invalid values are treated as missing. Ambiguous numeric dates use "
                    "a month-first fallback and should be checked against the source locale."
                ),
            }
        )
    high_cardinality = [
        str(item["name"])
        for item in columns
        if item.get("top_values") is not None
        and not item["identifier_like"]
        and not item["sensitive"]
        and not item["date_like"]
        and item["unique"] >= 25
        and item["unique_pct"] >= 20
    ]
    if high_cardinality:
        observations.append(
            {
                "severity": "warning",
                "title": "High-cardinality categories may expand the feature space",
                "detail": (
                    "Review these fields for free text, identifiers, or rare categories before "
                    "one-hot encoding: "
                    + ", ".join(high_cardinality[:5])
                    + (" and others" if len(high_cardinality) > 5 else ".")
                ),
            }
        )
    imbalanced = [item for item in binary_targets if item.get("minority_pct", 50) < 10]
    for item in imbalanced[:3]:
        observations.append(
            {
                "severity": "warning",
                "title": "Potential binary target imbalance",
                "detail": (
                    f"'{item['name']}' has only {item['minority_pct']:.2f}% of records "
                    "in its smaller class. Use stratified evaluation and review "
                    "precision-recall metrics."
                ),
            }
        )
    if not observations:
        observations.append(
            {
                "severity": "info",
                "title": "No major structural issue detected",
                "detail": (
                    "The quick checks found no missingness, duplicates, constant fields, or "
                    "obvious high-cardinality categories. This does not establish predictive "
                    "signal or business suitability."
                ),
            }
        )
    return observations[:7]



def _build_workflow_recommendations(
    frame: pd.DataFrame,
    automl: dict[str, Any],
    columns: list[dict[str, Any]],
    date_columns: set[str],
    identifier_columns: set[str],
    numeric_columns: list[str],
    boolean_columns: list[str],
) -> dict[str, Any]:
    """Recommend supported analysis paths without silently queueing a job."""
    row_count = int(len(frame))
    by_name = {str(item["name"]): item for item in columns}
    resolved_target = automl.get("recommended_target")
    target_names = (
        {str(resolved_target)}
        if resolved_target and automl.get("problem_type") != "undetermined"
        else set()
    )

    supervised_supported = bool(automl.get("training_supported"))
    supervised_candidates = len(automl.get("target_candidates") or [])
    if supervised_supported:
        supervised_status = "recommended"
        supervised_reason = str(
            automl.get("rationale")
            or "A supported supervised target was detected."
        )
    elif supervised_candidates:
        supervised_status = "review"
        supervised_reason = (
            "Potential outcome fields were found, but target intent is ambiguous "
            "or requires manual confirmation. No target will be selected silently."
        )
    else:
        supervised_status = "unavailable"
        supervised_reason = (
            "No supported outcome column was detected. Use a target-free analysis "
            "or select a verified outcome field if one exists."
        )

    usable_features: list[str] = []
    for column in frame.columns:
        name = str(column)
        lowered = name.casefold()
        if (
            name in identifier_columns
            or name in date_columns
            or name in target_names
            or is_explicit_target_field_name(name)
            or is_secondary_outcome_candidate(frame, name)
            or bool(by_name.get(name, {}).get("sensitive"))
            or any(term in lowered for term in POST_OUTCOME_TERMS)
            or is_post_call_duration(frame, name)
        ):
            continue
        series = frame[column]
        if int(series.nunique(dropna=True)) <= 1:
            continue
        if (
            pd.api.types.is_numeric_dtype(series.dtype)
            or pd.api.types.is_bool_dtype(series.dtype)
        ):
            if _finite_numeric(series).nunique(dropna=True) > 1:
                usable_features.append(name)
            continue
        unique_count = int(series.nunique(dropna=True))
        unique_ratio = unique_count / max(1, int(series.notna().sum()))
        if unique_count < 500 or unique_ratio < 0.80:
            usable_features.append(name)

    if row_count >= 10 and usable_features:
        clustering_status = "recommended"
        clustering_reason = (
            f"{len(usable_features)} candidate feature(s) remain after excluding "
            "sensitive, identifier, date, outcome, post-outcome and constant fields. "
            "The clustering worker still checks whether distinct structure exists."
        )
    else:
        clustering_status = "unavailable"
        clustering_reason = (
            "Clustering needs at least 10 records and one usable non-constant feature."
        )

    if row_count >= 20 and usable_features:
        anomaly_status = "recommended"
        anomaly_reason = (
            "The dataset meets the minimum row count and has candidate features. "
            "Anomaly scores rank unusual records; they are not verified fraud labels."
        )
    else:
        anomaly_status = "unavailable"
        anomaly_reason = (
            "Anomaly detection needs at least 20 records and one usable feature."
        )

    date_candidates = []
    for name in sorted(date_columns):
        lowered = str(name).casefold()
        if any(token in lowered for token in ("birth", "dob", "birthday")):
            continue
        summary = by_name.get(name, {}).get("date_summary") or {}
        if int(summary.get("unique_dates") or 0) >= 20:
            date_candidates.append(str(name))

    measure_candidates = []
    for name in numeric_columns:
        series = _finite_numeric(frame[name])
        lowered = str(name).casefold()
        if (
            str(name) in identifier_columns
            or bool(by_name.get(str(name), {}).get("sensitive"))
            or any(term in lowered for term in POST_OUTCOME_TERMS)
            or is_post_call_duration(frame, str(name))
        ):
            continue
        if len(series) >= 20 and int(series.nunique()) >= 10:
            measure_candidates.append(str(name))

    def date_semantic_score(name: str) -> int:
        lowered = name.casefold()
        return sum(
            2
            for token in (
                "date", "time", "timestamp", "created", "updated", "transaction",
                "order", "event", "recorded", "admission", "enrollment", "visit",
                "attendance", "period", "month",
            )
            if token in lowered
        )

    ranked_dates = sorted(
        ((date_semantic_score(name), name) for name in date_candidates),
        reverse=True,
    )
    ambiguous_date_axis = (
        len(ranked_dates) > 1 and ranked_dates[0][0] == ranked_dates[1][0]
    )
    semantic_measures = [
        name
        for name in measure_candidates
        if by_name.get(name, {}).get("semantic_type") != "generic_numeric"
    ]

    if date_candidates and measure_candidates:
        if ambiguous_date_axis:
            forecast_status = "review"
            forecast_reason = (
                "Multiple date fields are equally plausible time axes. Choose the event "
                "date before a forecast is queued."
            )
        elif not semantic_measures or len(measure_candidates) > 5:
            forecast_status = "review"
            forecast_reason = (
                "Numeric fields exist, but a defensible measure/aggregation is not clear "
                "or more than five measures are eligible. Choose the measure explicitly."
            )
        else:
            forecast_status = "recommended"
            forecast_reason = (
                "A defensible date axis and named numeric measure(s) are available. "
                "The forecast worker verifies at least 20 aggregated periods and "
                "chronological backtest feasibility."
            )
    elif date_columns and measure_candidates:
        forecast_status = "review"
        forecast_reason = (
            "Date fields exist, but none has 20 distinct valid dates. Verify the "
            "source date format and whether the dataset contains enough history."
        )
    else:
        forecast_status = "unavailable"
        forecast_reason = (
            "Forecasting requires a valid date/time field and a numeric measure "
            "with sufficient variation and at least 20 aggregated periods."
        )

    workflows = [
        {
            "key": "supervised",
            "title": "Classification or regression",
            "status": supervised_status,
            "reason": supervised_reason,
            "candidate_count": supervised_candidates,
        },
        {
            "key": "clustering",
            "title": "Customer or record segmentation",
            "status": clustering_status,
            "reason": clustering_reason,
            "candidate_count": len(usable_features),
        },
        {
            "key": "anomaly",
            "title": "Anomaly detection",
            "status": anomaly_status,
            "reason": anomaly_reason,
            "candidate_count": len(usable_features),
        },
        {
            "key": "forecast",
            "title": "Time-series forecasting",
            "status": forecast_status,
            "reason": forecast_reason,
            "candidate_count": len(date_candidates) + len(measure_candidates),
        },
    ]
    recommended = next(
        (item["key"] for item in workflows if item["status"] == "recommended"),
        None,
    )
    return {
        "schema_version": 1,
        "recommended_workflow": recommended,
        "workflows": workflows,
        "requires_user_confirmation": any(
            item["status"] == "review" for item in workflows
        ),
        "execution_is_automatic": True,
    }

def profile_dataset(frame: pd.DataFrame) -> dict[str, Any]:
    """Return privacy-preserving quality, distribution and business-oriented summaries."""
    if frame.empty:
        raise ValueError("Cannot profile an empty dataset.")

    row_count, column_count = frame.shape
    missing_total = int(frame.isna().sum().sum())
    columns: list[dict[str, Any]] = []
    warnings: list[str] = []
    numeric_columns = set(infer_numeric_columns(frame))
    boolean_columns = set(infer_boolean_columns(frame))
    date_columns = set(infer_date_columns(frame))
    identifier_columns = set(infer_identifier_columns(frame))
    categorical_columns = [
        str(column)
        for column in frame.columns
        if str(column) not in numeric_columns
        and str(column) not in boolean_columns
        and str(column) not in date_columns
    ]

    if row_count > PROFILE_SAMPLE_ROWS:
        analysis_sample = frame.sample(
            n=PROFILE_SAMPLE_ROWS,
            random_state=PROFILE_SAMPLE_SEED,
        )
    else:
        analysis_sample = frame

    for column in frame.columns:
        series = frame[column]
        unique_count = int(series.nunique(dropna=True))
        missing_count = int(series.isna().sum())
        column_name = str(column)
        lowered = column_name.lower()
        sensitive_field = is_sensitive_column_name(column_name)
        identifier_field = column_name in identifier_columns
        date_field = column_name in date_columns
        is_boolean = column_name in boolean_columns
        is_numeric = column_name in numeric_columns
        text_field = is_text_like(series)
        detected_type = (
            "date" if date_field
            else "boolean" if is_boolean
            else "numeric" if is_numeric
            else "text" if text_field
            else "categorical"
        )
        constant_field = unique_count <= 1
        secondary_outcome_field = is_secondary_outcome_candidate(frame, column_name)
        feature_role = (
            "constant" if constant_field
            else "identifier" if identifier_field
            else "outcome_candidate" if secondary_outcome_field
            else "sensitive" if sensitive_field
            else "feature"
        )
        training_action = (
            "excluded"
            if constant_field or identifier_field or secondary_outcome_field
            else "included"
        )
        training_reason = (
            "No observed variation; this field cannot distinguish records."
            if constant_field
            else "Identifier-like field; excluded by default to reduce memorization."
            if identifier_field
            else (
                "Possible separate classification outcome or label; excluded by default "
                "because it may not exist when new records are scored. Select it explicitly "
                "only after confirming prediction-time availability."
            )
            if secondary_outcome_field
            else (
                "Potentially sensitive field; included but flagged for fairness "
                "and privacy review."
            )
            if sensitive_field
            else "Eligible predictor; included in task-appropriate preprocessing."
        )
        processing = {
            "date": "Safely parsed into numeric temporal features.",
            "boolean": "Normalized to a 0/1 numeric feature.",
            "numeric": "Numeric coercion, missing-value imputation and scaling.",
            "text": (
                "Retained as text-like data; current trainer uses bounded categorical encoding."
            ),
            "categorical": (
                "Missing-value imputation and one-hot encoding with rare-level handling."
            ),
        }[detected_type]
        item: dict[str, Any] = {
            "name": column_name,
            "dtype": (
                "date" if date_field
                else "boolean" if is_boolean
                else str(series.dtype)
            ),
            "detected_type": detected_type,
            "feature_role": feature_role,
            "training_action": training_action,
            "training_reason": training_reason,
            "processing": processing,
            "missing": missing_count,
            "missing_pct": round(100.0 * missing_count / row_count, 2),
            "unique": unique_count,
            "unique_pct": round(100.0 * unique_count / row_count, 2),
            "sensitive": sensitive_field,
            "identifier_like": identifier_field,
            "date_like": date_field,
        }

        if date_field:
            non_missing_dates = series.loc[series.notna()]
            parsed_dates = non_missing_dates.map(date_value_to_epoch_days)
            invalid_date_count = int(parsed_dates.isna().sum())
            ambiguous_date_count = int(
                non_missing_dates.map(is_ambiguous_date_value).sum()
            )
            item["date_parse"] = {
                "valid": int(len(parsed_dates) - invalid_date_count),
                "invalid": invalid_date_count,
                "ambiguous": ambiguous_date_count,
            }
            if not sensitive_field and not identifier_field:
                item["date_summary"] = _date_summary(parsed_dates)
            if invalid_date_count:
                warnings.append(
                    f"'{column_name}' contains {invalid_date_count:,} non-empty values "
                    "that could not be parsed as dates. They will be treated as missing "
                    "during modelling."
                )
            if ambiguous_date_count:
                warnings.append(
                    f"'{column_name}' contains {ambiguous_date_count:,} ambiguous numeric "
                    "dates. They were interpreted month-first; verify the source locale "
                    "before relying on temporal analysis."
                )

        if is_boolean:
            normalized_boolean = normalize_boolean_series(series)
            item["summary"] = (
                None
                if sensitive_field or identifier_field
                else {
                    "true_count": int(
                        normalized_boolean.eq(True).fillna(False).sum()
                    ),
                    "false_count": int(
                        normalized_boolean.eq(False).fillna(False).sum()
                    ),
                }
            )
        elif is_numeric:
            item["semantic_type"] = (
                "suppressed"
                if sensitive_field or identifier_field
                else _metric_semantic(column_name)
            )
            if sensitive_field or identifier_field:
                # Suppress even aggregates for sensitive/identifier-like fields.
                item["summary"] = None
            else:
                numeric_source = (
                    series.astype("string")
                    .str.strip()
                    .str.replace(r"^[£$€₹]\s*", "", regex=True)
                    .str.replace(",", "", regex=False)
                    .str.replace("%", "", regex=False)
                )
                sample_source = (
                    analysis_sample[column].astype("string")
                    .str.strip()
                    .str.replace(r"^[£$€₹]\s*", "", regex=True)
                    .str.replace(",", "", regex=False)
                    .str.replace("%", "", regex=False)
                )
                item["summary"] = _numeric_summary(
                    pd.to_numeric(numeric_source, errors="coerce"),
                    pd.to_numeric(sample_source, errors="coerce"),
                )
        elif sensitive_field or identifier_field or date_field:
            item["top_values"] = []
            item["category_summary"] = None
        else:
            # Store category counts only; do not persist customer labels or free text.
            counts = (
                series.astype("string")
                .fillna("<missing>")
                .value_counts()
                .head(5)
            )
            item["top_values"] = [
                {"count": int(count)} for count in counts.values
            ]
            item["category_summary"] = _category_summary(series)

        if sensitive_field:
            warnings.append(
                f"'{column_name}' may contain sensitive or protected information. Review legal "
                "basis, fairness implications, and whether it is appropriate "
                "to use before modelling."
            )
        if identifier_field:
            warnings.append(
                f"'{column_name}' looks like an identifier. It will be excluded from model "
                "predictors automatically to reduce leakage and overfitting."
            )
        if date_field:
            warnings.append(
                f"'{column_name}' looks like a date. It will be parsed into a numeric temporal "
                "feature instead of being one-hot encoded as a category."
            )
        if any(term in lowered for term in POST_OUTCOME_TERMS):
            warnings.append(
                f"'{column_name}' may only be known after a campaign interaction. Check "
                "prediction-time availability carefully to avoid target leakage."
            )
        columns.append(item)

    if missing_total:
        warnings.append(
            f"{missing_total:,} cells "
            f"({100.0 * missing_total / (row_count * column_count):.2f}%) "
            "are missing. Review missingness patterns before training."
        )
    numeric_values = frame.select_dtypes(include=[np.number])
    infinite_cells = (
        int(
            np.isinf(
                numeric_values.to_numpy(
                    dtype=float,
                    na_value=np.nan,
                )
            ).sum()
        )
        if numeric_columns
        else 0
    )
    if infinite_cells:
        warnings.append(
            f"{infinite_cells:,} numeric cells contain positive or negative infinity; "
            "they will be treated as missing during modelling."
        )

    duplicates = int(frame.duplicated().sum())
    binary_targets = _binary_target_candidates(frame, columns)
    automl = build_automl_assessment(frame, binary_targets, columns)
    observations = _build_observations(
        columns,
        binary_targets,
        missing_total,
        duplicates,
        row_count,
    )
    leakage_suspects = automl.get("leakage_suspects") or []
    if leakage_suspects:
        suspect_names = ", ".join(
            str(item["column"]) for item in leakage_suspects[:4]
        )
        auto_excluded = automl.get("auto_excluded_columns") or []
        observations.append(
            {
                "severity": "warning",
                "title": "Potential target leakage requires review",
                "detail": (
                    f"Review these fields for post-outcome information or copied labels: "
                    f"{suspect_names}. "
                    + (
                        f"{len(auto_excluded)} high-confidence field(s) will be excluded "
                        "from model predictors automatically."
                        if auto_excluded
                        else "No field has been automatically excluded."
                    )
                ),
            }
        )
    if duplicates:
        warnings.append(f"The dataset contains {duplicates:,} fully duplicated rows.")
    if not warnings:
        warnings.append(
            "No automatic data-quality warnings were detected. "
            "This is not a guarantee of data suitability."
        )

    insights = _build_dataset_insights(
        frame,
        columns,
        numeric_columns,
        categorical_columns,
        row_count,
        analysis_sample,
    )
    # Mining operates on a reproducible bounded sample. It stores only anonymized
    # category/quantile levels and aggregate support, confidence, and lift statistics.
    association_rules = mine_association_rules(analysis_sample, columns)
    # Free-text analysis records aggregate structure/quality measures only; it never
    # persists token strings, phrases, or example records.
    text_analysis = summarize_text_columns(analysis_sample, columns)
    analysis_plan = _build_workflow_recommendations(
        frame,
        automl,
        columns,
        date_columns,
        identifier_columns,
        numeric_columns,
        boolean_columns,
    )
    return {
        "schema_version": 7,
        "rows": int(row_count),
        "columns_count": int(column_count),
        "memory_mb": round(
            float(frame.memory_usage(index=True, deep=True).sum()) / (1024**2),
            3,
        ),
        "missing_cells": missing_total,
        "duplicate_rows": duplicates,
        "numeric_columns": sorted(numeric_columns),
        "boolean_columns": sorted(boolean_columns),
        "categorical_columns": [str(column) for column in categorical_columns],
        "date_columns": sorted(date_columns),
        "identifier_columns": sorted(identifier_columns),
        "binary_targets": binary_targets,
        "automl": automl,
        "analysis_plan": analysis_plan,
        "columns": columns,
        "observations": observations,
        "insights": insights,
        "association_rules": association_rules,
        "text_analysis": text_analysis,
        "statistical_context": {
            "analysis_sample_rows": int(len(analysis_sample)),
            "sample_row_limit": PROFILE_SAMPLE_ROWS,
            "sample_seed": PROFILE_SAMPLE_SEED,
            "sample_method": (
                "fixed_seed_random_sample"
                if row_count > PROFILE_SAMPLE_ROWS
                else "full_dataset"
            ),
            "findings_are_descriptive": True,
        },
        "warnings": list(dict.fromkeys(warnings)),
        # No raw values, category labels or row previews are persisted in metadata.
        "preview": [],
    }
