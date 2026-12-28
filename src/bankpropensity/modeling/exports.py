"""Safe CSV and presentation-ready XLSX exports for model decision support."""

from __future__ import annotations

import re
from collections.abc import Iterator
from io import BytesIO, StringIO
from typing import Any

import pandas as pd
from openpyxl.formatting.rule import DataBarRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.page import PageMargins
from openpyxl.worksheet.table import Table, TableStyleInfo

DANGEROUS_FORMULA_PREFIXES = ("=", "+", "-", "@", "|", "\t", "\r", "\n")
# Strip ASCII whitespace, control chars, BOM, NBSP, and zero-width / Unicode spaces.
_LEADING_IGNORABLE_RE = re.compile(
    r"^[\s\x00-\x1f\u00a0\u1680\u2000-\u200f\u2028-\u202f\u205f\u3000\ufeff]+"
)

_NAVY = "183B56"
_BLUE = "245B78"
_PALE_BLUE = "EAF1F6"
_PALE_GREY = "F4F6F8"
_GRID = "D8E0E8"
_MUTED = "52616B"
_WHITE = "FFFFFF"


def _safe_spreadsheet_text(value: str) -> str:
    """Prefix formula-like text so spreadsheet applications treat it as literal text."""
    if not value:
        return value
    if value[0] in DANGEROUS_FORMULA_PREFIXES:
        return "'" + value
    candidate = _LEADING_IGNORABLE_RE.sub("", value)
    if candidate and candidate[0] in DANGEROUS_FORMULA_PREFIXES:
        return "'" + value
    return value


def _safe_headers(columns: list[Any]) -> list[str]:
    """Sanitize headers and keep them unique after sanitization."""
    result: list[str] = []
    used: set[str] = set()
    for original in columns:
        name = _safe_spreadsheet_text(str(original))
        candidate = name
        suffix = 2
        while candidate in used:
            candidate = f"{name}_{suffix}"
            suffix += 1
        used.add(candidate)
        result.append(candidate)
    return result


def _sanitize_series(series: pd.Series) -> pd.Series:
    if not (
        pd.api.types.is_object_dtype(series.dtype) or pd.api.types.is_string_dtype(series.dtype)
    ):
        return series
    as_str = series.astype("string")
    starts_dangerous = as_str.str.match(
        r"^(?:[\s\x00-\x1f\u00a0\u1680\u2000-\u200f\u2028-\u202f"
        r"\u205f\u3000\ufeff]*[=+\-@|\t\r\n])",
        na=False,
    )
    if not bool(starts_dangerous.any()):
        return series
    sanitized = series.copy()
    mask = starts_dangerous.to_numpy(dtype=bool, na_value=False)
    # Prefix only the flagged rows instead of invoking a Python lambda on every cell.
    sanitized.loc[mask] = "'" + as_str.loc[mask].astype(str)
    return sanitized


def _safe_export_frame(frame: pd.DataFrame) -> pd.DataFrame:
    safe = frame.copy()
    safe.columns = _safe_headers(list(safe.columns))
    for column in safe.columns:
        safe[column] = _sanitize_series(safe[column])
    return safe


def iter_csv_bytes(frame: pd.DataFrame, *, chunk_rows: int = 2_000) -> Iterator[bytes]:
    """Stream a sanitized CSV export in bounded chunks (UTF-8 with BOM for Excel)."""
    headers = _safe_headers(list(frame.columns))
    yield b"\xef\xbb\xbf"
    if len(frame) == 0:
        buf = StringIO()
        pd.DataFrame(columns=headers).to_csv(buf, index=False)
        yield buf.getvalue().encode("utf-8")
        return

    for start in range(0, len(frame), chunk_rows):
        chunk = frame.iloc[start : start + chunk_rows].copy()
        chunk.columns = headers
        for column in chunk.columns:
            chunk[column] = _sanitize_series(chunk[column])
        buf = StringIO()
        chunk.to_csv(buf, index=False, header=(start == 0))
        yield buf.getvalue().encode("utf-8")


def csv_bytes(frame: pd.DataFrame) -> bytes:
    return b"".join(iter_csv_bytes(frame))


def _safe_sheet_name(name: str) -> str:
    cleaned = re.sub(r"[\\/*?:\[\]]", "_", name).strip()
    return (cleaned or "Sheet")[:31]


def _safe_cell_value(value: Any) -> Any:
    """Sanitize free-form strings in workbook metadata as well as tabular data."""
    if isinstance(value, str):
        return _safe_spreadsheet_text(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return _safe_spreadsheet_text(str(value))


def _write_title(sheet: Any, title: str, subtitle: str, last_column: int) -> None:
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_column)
    title_cell = sheet.cell(1, 1, title)
    title_cell.fill = PatternFill("solid", fgColor=_NAVY)
    title_cell.font = Font(name="Aptos Display", size=16, bold=True, color=_WHITE)
    title_cell.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 32

    sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=last_column)
    subtitle_cell = sheet.cell(2, 1, subtitle)
    subtitle_cell.fill = PatternFill("solid", fgColor=_PALE_BLUE)
    subtitle_cell.font = Font(name="Aptos", size=10, color=_MUTED, italic=True)
    subtitle_cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[2].height = 30
    sheet.sheet_view.showGridLines = False


def _write_metadata_block(
    sheet: Any,
    rows: list[tuple[str, Any]],
    *,
    start_row: int,
    start_column: int = 1,
    label_width: float = 25,
    value_width: float = 34,
    value_span: int = 1,
) -> None:
    label_fill = PatternFill("solid", fgColor=_PALE_BLUE)
    value_fill = PatternFill("solid", fgColor="FAFBFC")
    bottom = Side(style="hair", color=_GRID)
    for offset, (label, value) in enumerate(rows):
        row = start_row + offset
        label_cell = sheet.cell(row, start_column, _safe_cell_value(label))
        value_cell = sheet.cell(row, start_column + 1, _safe_cell_value(value))
        if value_span > 1:
            sheet.merge_cells(
                start_row=row,
                start_column=start_column + 1,
                end_row=row,
                end_column=start_column + value_span,
            )
        label_cell.fill = label_fill
        label_cell.font = Font(name="Aptos", size=9, bold=True, color=_NAVY)
        label_cell.alignment = Alignment(vertical="center", wrap_text=True)
        value_cell.fill = value_fill
        value_cell.font = Font(name="Aptos", size=9, color="24313A")
        value_cell.alignment = Alignment(vertical="center", wrap_text=True)
        for cell in (label_cell, value_cell):
            cell.border = Border(bottom=bottom)
        sheet.row_dimensions[row].height = 28 if value_span > 1 else 22
    sheet.column_dimensions[get_column_letter(start_column)].width = label_width
    sheet.column_dimensions[get_column_letter(start_column + 1)].width = value_width


def _style_table(
    sheet: Any,
    *,
    header_row: int,
    last_row: int,
    widths: list[float],
    number_formats: dict[int, str] | None = None,
    table_name: str,
    freeze_cell: str,
    wrap_columns: set[int] | None = None,
) -> None:
    last_column = len(widths)
    if last_row <= header_row:
        return
    ref = f"A{header_row}:{sheet.cell(last_row, last_column).coordinate}"
    table = Table(displayName=table_name, ref=ref)
    table.tableStyleInfo = TableStyleInfo(
        name="TableStyleMedium2",
        showFirstColumn=False,
        showLastColumn=False,
        showRowStripes=True,
        showColumnStripes=False,
    )
    sheet.add_table(table)
    sheet.freeze_panes = freeze_cell
    sheet.auto_filter.ref = ref
    sheet.row_dimensions[header_row].height = 38

    header_fill = PatternFill("solid", fgColor=_NAVY)
    header_font = Font(name="Aptos", size=9, bold=True, color=_WHITE)
    body_font = Font(name="Aptos", size=9, color="24313A")
    bottom = Side(style="hair", color=_GRID)
    wrapped_columns = wrap_columns or {1}
    for column, width in enumerate(widths, start=1):
        letter = get_column_letter(column)
        sheet.column_dimensions[letter].width = width
        header_cell = sheet.cell(header_row, column)
        header_cell.fill = header_fill
        header_cell.font = header_font
        header_cell.alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
        for row in range(header_row + 1, last_row + 1):
            cell = sheet.cell(row, column)
            cell.font = body_font
            cell.alignment = Alignment(
                horizontal="left" if column == 1 or column in wrapped_columns else "right",
                vertical="center",
                wrap_text=(column in wrapped_columns),
            )
            cell.border = Border(bottom=bottom)
            if number_formats and column in number_formats:
                cell.number_format = number_formats[column]
            minimum_height = 34 if column == 6 else 28 if column in wrapped_columns else 19
            sheet.row_dimensions[row].height = max(
                sheet.row_dimensions[row].height or 15,
                minimum_height,
            )

    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.page_margins = PageMargins(
        left=0.25, right=0.25, top=0.45, bottom=0.45, header=0.2, footer=0.2
    )
    sheet.print_title_rows = f"{header_row}:{header_row}"
    sheet.sheet_properties.pageSetUpPr.autoPageBreaks = False


def _write_note(sheet: Any, row: int, text: str, last_column: int) -> None:
    sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_column)
    cell = sheet.cell(row, 1, _safe_cell_value(text))
    cell.fill = PatternFill("solid", fgColor="FFF7E6")
    cell.font = Font(name="Aptos", size=9, color="705214", italic=True)
    cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[row].height = 34


def _feature_export_rows(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    """Prepare feature rows without assigning a false sign to grouped categories.

    For one-hot encoded categorical predictors, the sum of coefficients across levels
    is not a meaningful global direction. Numeric and boolean coefficients are signed
    on the standardized input scale. Tree feature importances are unsigned.
    """
    numeric_features = set(bundle.get("numeric_columns", [])) | set(
        bundle.get("boolean_columns", [])
    )
    categorical_features = set(bundle.get("categorical_columns", []))
    estimators = bundle.get("estimators", {})
    rows: list[dict[str, Any]] = []

    for model, items in bundle.get("importance_by_model", {}).items():
        estimator = estimators.get(model)
        is_linear = estimator is not None and hasattr(estimator, "coef_")
        for item in items:
            feature = str(item.get("feature", ""))
            signed_weight: float | None = None
            if is_linear and feature in numeric_features:
                raw_weight = item.get("signed_weight")
                signed_weight = float(raw_weight) if raw_weight is not None else None
                if signed_weight is None:
                    interpretation = "Not available — coefficient missing"
                elif signed_weight > 0:
                    interpretation = "Higher standardized value raises model log-odds"
                elif signed_weight < 0:
                    interpretation = "Higher standardized value lowers model log-odds"
                else:
                    interpretation = "No net linear direction"
            elif is_linear and feature in categorical_features:
                interpretation = (
                    "Not applicable — grouped one-hot categories have no single direction"
                )
            elif is_linear:
                interpretation = "Not available — feature type missing from model schema"
            else:
                interpretation = "Not applicable — tree importance is unsigned"

            rows.append(
                {
                    "Model": model,
                    "Feature": feature,
                    "Grouped importance": float(item.get("importance", 0.0)),
                    "Share of model importance (%)": float(item.get("relative_pct", 0.0)),
                    "Signed coefficient (standardized)": signed_weight,
                    "Direction / interpretation": interpretation,
                }
            )
    return rows


def _multitask_metrics_xlsx_bytes(
    bundle: dict[str, Any], metadata: dict[str, Any]
) -> bytes:
    task_type = str(bundle.get("task_type"))
    multiclass = task_type == "multiclass_classification"
    if multiclass:
        columns = [
            ("model", "Model"),
            ("accuracy", "Accuracy"),
            ("balanced_accuracy", "Balanced accuracy"),
            ("macro_precision", "Macro precision"),
            ("macro_recall", "Macro recall"),
            ("macro_f1", "Macro F1"),
            ("weighted_f1", "Weighted F1"),
            ("macro_roc_auc_ovr", "Macro ROC-AUC (OvR)"),
            ("log_loss", "Log loss"),
        ]
        title = "Multiclass classification — held-out test metrics"
        note = (
            "Metrics are calculated on the held-out test partition. Model selection uses "
            "validation macro F1 and balanced accuracy; no binary threshold is applied."
        )
    else:
        columns = [
            ("model", "Model"),
            ("mae", "Mean absolute error"),
            ("rmse", "Root mean squared error"),
            ("median_absolute_error", "Median absolute error"),
            ("r2", "R-squared"),
            ("mape_pct", "MAPE (%)"),
        ]
        title = "Regression — held-out test metrics"
        note = (
            "Metrics are calculated on the held-out test partition. Model selection uses "
            "validation RMSE, with MAE and R-squared as tie-breakers."
        )
    rows = []
    for model_name, metrics in bundle.get("test_metrics", {}).items():
        row = {"model": model_name}
        row.update({key: metrics.get(key) for key, _label in columns if key != "model"})
        rows.append({label: row.get(key) for key, label in columns})
    metric_frame = _safe_export_frame(
        pd.DataFrame(rows, columns=[label for _key, label in columns])
    )

    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        metric_frame.to_excel(writer, sheet_name="Test metrics", index=False, startrow=13)
        sheet = writer.sheets["Test metrics"]
        _write_title(sheet, "BankPropensity AI — Task-aware model workbook", note, len(columns))
        split = bundle.get("split", {})
        sizes = " / ".join(
            f"{int(split.get(key, 0)):,}"
            for key in ("train_rows", "validation_rows", "test_rows")
        )
        metadata_rows = [
            ("Dataset", metadata.get("filename", "Uploaded dataset")),
            ("Task type", task_type.replace("_", " ").title()),
            ("Target column", bundle.get("target_column", "Not recorded")),
            ("Champion", bundle.get("champion_name", "Not recorded")),
            ("Train / validation / test rows", sizes),
        ]
        if multiclass:
            metadata_rows.append(
                ("Target classes", ", ".join(bundle.get("target_classes", [])))
            )
        else:
            summary = bundle.get("target_counts", {})
            metadata_rows.append(
                (
                    "Target range",
                    f"{summary.get('min', 'N/A')} to {summary.get('max', 'N/A')}",
                )
            )
        _write_metadata_block(sheet, metadata_rows, start_row=4, value_span=3)
        _write_note(sheet, 12, note, len(columns))
        _style_table(
            sheet,
            header_row=14,
            last_row=14 + len(metric_frame),
            widths=[36] + [20] * (len(columns) - 1),
            number_formats={
                index: "0.0000"
                for index in range(2, len(columns) + 1)
            },
            table_name="TaskTestMetricsTable",
            freeze_cell="B15",
        )

        feature_rows = _feature_export_rows(bundle)
        feature_frame = _safe_export_frame(
            pd.DataFrame(
                feature_rows,
                columns=[
                    "Model",
                    "Feature",
                    "Grouped importance",
                    "Share of model importance (%)",
                    "Signed coefficient (standardized)",
                    "Direction / interpretation",
                ],
            )
        )
        feature_frame.to_excel(
            writer, sheet_name="Feature importance", index=False, startrow=6
        )
        feature_sheet = writer.sheets["Feature importance"]
        _write_title(
            feature_sheet,
            "Grouped feature importance",
            "Importance is grouped by original predictor. These values describe model "
            "reliance, not causal effects.",
            6,
        )
        _style_table(
            feature_sheet,
            header_row=7,
            last_row=7 + len(feature_frame),
            widths=[36, 25, 20, 24, 27, 58],
            number_formats={3: "0.0000", 4: '0.0"%"'},
            table_name="TaskFeatureImportanceTable",
            freeze_cell="B8",
            wrap_columns={1, 2, 6},
        )

        distributions = []
        for partition in ("train", "validation", "test"):
            distribution = split.get(f"{partition}_target_distribution", {})
            if multiclass:
                for label, count in (distribution.get("counts") or {}).items():
                    distributions.append(
                        {
                            "Partition": partition.title(),
                            "Target class": label,
                            "Rows": count,
                            "Share (%)": 100.0
                            * float((distribution.get("proportions") or {}).get(label, 0.0)),
                        }
                    )
            else:
                distributions.append(
                    {
                        "Partition": partition.title(),
                        "Target class": "Numeric target",
                        "Rows": distribution.get("count"),
                        "Share (%)": None,
                        "Mean": distribution.get("mean"),
                        "Median": distribution.get("median"),
                        "Minimum": distribution.get("min"),
                        "Maximum": distribution.get("max"),
                    }
                )
        distribution_frame = _safe_export_frame(pd.DataFrame(distributions))
        distribution_frame.to_excel(
            writer, sheet_name="Target distribution", index=False, startrow=6
        )
        distribution_sheet = writer.sheets["Target distribution"]
        _write_title(
            distribution_sheet,
            "Target distribution by data partition",
            "The split was created before preprocessing and model fitting. Test data was "
            "not used to select the champion.",
            max(4, len(distribution_frame.columns)),
        )
        _style_table(
            distribution_sheet,
            header_row=7,
            last_row=7 + len(distribution_frame),
            widths=[18, 28] + [18] * max(0, len(distribution_frame.columns) - 2),
            number_formats={3: "0", 4: "0.0"},
            table_name="TargetDistributionTable",
            freeze_cell="B8",
        )
    return output.getvalue()


def metrics_xlsx_bytes(
    bundle: dict[str, Any], metadata: dict[str, Any] | None = None
) -> bytes:
    """Export model metrics with readable layouts and explicit interpretation limits."""
    metadata = metadata or {}
    if bundle.get("task_type", "binary_classification") != "binary_classification":
        return _multitask_metrics_xlsx_bytes(bundle, metadata)
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        # Sheet 1: executive summary plus held-out model comparison.
        metric_columns = [
            ("model", "Model"),
            ("threshold", "Decision threshold"),
            ("accuracy", "Accuracy"),
            ("balanced_accuracy", "Balanced accuracy"),
            ("precision", "Precision"),
            ("recall", "Recall"),
            ("f1", "F1 score"),
            ("roc_auc", "ROC-AUC"),
            ("pr_auc", "PR-AUC"),
            ("log_loss", "Log loss"),
            ("brier_score", "Brier score"),
            ("confusion_tn", "True negatives"),
            ("confusion_fp", "False positives"),
            ("confusion_fn", "False negatives"),
            ("confusion_tp", "True positives"),
        ]
        metric_rows: list[dict[str, Any]] = []
        for model, values in bundle.get("test_metrics", {}).items():
            confusion = values.get("confusion_matrix", {})
            row: dict[str, Any] = {"model": model}
            row.update(
                {
                    key: values.get(key)
                    for key, _label in metric_columns
                    if key != "model"
                }
            )
            row.update(
                {
                    f"confusion_{key}": confusion.get(key, 0)
                    for key in ("tn", "fp", "fn", "tp")
                }
            )
            metric_rows.append(row)
        metric_frame = pd.DataFrame(
            [
                {label: row.get(key) for key, label in metric_columns}
                for row in metric_rows
            ],
            columns=[label for _key, label in metric_columns],
        )
        metric_sheet_name = _safe_sheet_name("Test metrics")
        metric_frame = _safe_export_frame(metric_frame)
        metric_frame.to_excel(writer, sheet_name=metric_sheet_name, index=False, startrow=13)
        metrics_sheet = writer.sheets[metric_sheet_name]
        _write_title(
            metrics_sheet,
            "BankPropensity AI — Model validation workbook",
            "Held-out test metrics. The champion is selected using validation data; "
            "the test set is reserved for final evaluation.",
            len(metric_columns),
        )

        split = bundle.get("split", {})
        split_sizes = " / ".join(
            f"{int(split.get(key, 0)):,}"
            for key in ("train_rows", "validation_rows", "test_rows")
        )
        metadata_rows = [
            ("Dataset", metadata.get("filename", "Uploaded dataset")),
            ("Target column", bundle.get("target_column", "Not recorded")),
            ("Positive class", bundle.get("positive_label", "Not recorded")),
            ("Negative class", bundle.get("negative_label", "Not recorded")),
            ("Validation-selected champion", bundle.get("champion_name", "Not recorded")),
            ("Train / validation / test rows", split_sizes),
            ("Model trained at", bundle.get("created_at", "Not recorded")),
        ]
        _write_metadata_block(metrics_sheet, metadata_rows, start_row=4, value_span=2)

        champion_metrics = bundle.get("champion_test_metrics", {})
        summary_metrics = [
            ("Champion test ROC-AUC", champion_metrics.get("roc_auc")),
            ("Balanced accuracy", champion_metrics.get("balanced_accuracy")),
            ("Precision", champion_metrics.get("precision")),
            ("Recall", champion_metrics.get("recall")),
            ("F1 score", champion_metrics.get("f1")),
            ("Decision threshold", champion_metrics.get("threshold")),
            ("Held-out test rows", split.get("test_rows", "Not recorded")),
        ]
        _write_metadata_block(
            metrics_sheet,
            summary_metrics,
            start_row=4,
            start_column=4,
            label_width=25,
            value_width=22,
        )
        metrics_sheet["E4"].number_format = "0.000"
        for cell_ref in ("E5", "E6", "E7", "E8", "E9"):
            metrics_sheet[cell_ref].number_format = "0.000"
        metrics_sheet["E9"].number_format = "0.0000"
        metrics_sheet["E10"].number_format = "0"
        _write_note(
            metrics_sheet,
            12,
            "Do not use held-out test metrics to re-select or tune the champion. A single "
            "random split does not establish out-of-time performance or causal uplift.",
            len(metric_columns),
        )
        metric_header_row = 14
        _style_table(
            metrics_sheet,
            header_row=metric_header_row,
            last_row=metric_header_row + len(metric_frame),
            widths=[34, 14, 12, 18, 12, 12, 11, 12, 12, 12, 12, 15, 15, 15, 15],
            number_formats={
                2: "0.0000",
                3: "0.000",
                4: "0.000",
                5: "0.000",
                6: "0.000",
                7: "0.000",
                8: "0.000",
                9: "0.000",
                10: "0.0000",
                11: "0.0000",
                12: "0",
                13: "0",
                14: "0",
                15: "0",
            },
            table_name="TestMetricsTable",
            freeze_cell=f"B{metric_header_row + 1}",
        )

        # Sheet 2: grouped feature importance, with no misleading sign for categories.
        feature_rows = _feature_export_rows(bundle)
        feature_frame = _safe_export_frame(
            pd.DataFrame(
                feature_rows,
                columns=[
                    "Model",
                    "Feature",
                    "Grouped importance",
                    "Share of model importance (%)",
                    "Signed coefficient (standardized)",
                    "Direction / interpretation",
                ],
            )
        )
        feature_sheet_name = _safe_sheet_name("Feature importance")
        feature_frame.to_excel(writer, sheet_name=feature_sheet_name, index=False, startrow=6)
        feature_sheet = writer.sheets[feature_sheet_name]
        _write_title(
            feature_sheet,
            "Grouped feature importance",
            "Importance is grouped by original predictor. Categorical predictors aggregate "
            "one-hot levels and do not have a single global coefficient direction.",
            6,
        )
        _write_note(
            feature_sheet,
            4,
            "For linear models, signed coefficients are shown only for numeric/boolean "
            "predictors and are measured on the standardized input scale. Tree importance "
            "is unsigned.",
            6,
        )
        feature_header_row = 7
        feature_last_row = feature_header_row + len(feature_frame)
        _style_table(
            feature_sheet,
            header_row=feature_header_row,
            last_row=feature_last_row,
            widths=[34, 25, 19, 23, 27, 58],
            number_formats={3: "0.0000", 4: '0.0"%"', 5: "0.0000;[Red]-0.0000;0.0000"},
            table_name="FeatureImportanceTable",
            freeze_cell=f"B{feature_header_row + 1}",
            wrap_columns={1, 2, 6},
        )
        interpretation_header = feature_sheet.cell(feature_header_row, 6)
        interpretation_header.border = Border(
            left=Side(style="thin", color=_GRID)
        )
        for row in range(feature_header_row + 1, feature_last_row + 1):
            interpretation_cell = feature_sheet.cell(row, 6)
            interpretation_cell.border = Border(
                left=Side(style="thin", color=_GRID),
                bottom=Side(style="hair", color=_GRID),
            )
            interpretation_cell.alignment = Alignment(
                horizontal="left", vertical="center", wrap_text=True, indent=1
            )
        if feature_last_row > feature_header_row:
            feature_sheet.conditional_formatting.add(
                f"D{feature_header_row + 1}:D{feature_last_row}",
                DataBarRule(
                    start_type="num",
                    start_value=0,
                    end_type="num",
                    end_value=100,
                    color="5B9BD5",
                    showValue=True,
                ),
            )

        # Sheet 3: split composition and prevalence, with rates formatted as percentages.
        split_values = bundle.get("split", {})
        split_method = split_values.get("method", "Not recorded")
        if split_method == "stratified_random_holdout":
            split_method = "Stratified random holdout"
        split_row = {
            "Split method": split_method,
            "Train rows": split_values.get("train_rows"),
            "Validation rows": split_values.get("validation_rows"),
            "Test rows": split_values.get("test_rows"),
            "Train positive rate": split_values.get("train_positive_rate"),
            "Validation positive rate": split_values.get("validation_positive_rate"),
            "Test positive rate": split_values.get("test_positive_rate"),
            "Random state": split_values.get("random_state"),
        }
        split_frame = _safe_export_frame(pd.DataFrame([split_row]))
        split_sheet_name = _safe_sheet_name("Data split")
        split_frame.to_excel(writer, sheet_name=split_sheet_name, index=False, startrow=10)
        split_sheet = writer.sheets[split_sheet_name]
        _write_title(
            split_sheet,
            "Dataset split and class prevalence",
            "Class prevalence is the share of rows belonging to the configured positive "
            "class in each partition.",
            8,
        )
        split_metadata_rows = [
            ("Source dataset", metadata.get("filename", "Uploaded dataset")),
            ("Target column", bundle.get("target_column", "Not recorded")),
            ("Positive class", bundle.get("positive_label", "Not recorded")),
            ("Negative class", bundle.get("negative_label", "Not recorded")),
            ("Validation-selected champion", bundle.get("champion_name", "Not recorded")),
        ]
        _write_metadata_block(
            split_sheet,
            split_metadata_rows,
            start_row=4,
            label_width=28,
            value_width=36,
            value_span=2,
        )
        _write_note(
            split_sheet,
            9,
            "A stratified random holdout is not an out-of-time evaluation. Review temporal "
            "drift, subgroup performance, feature availability, and leakage before use.",
            8,
        )
        split_header_row = 11
        _style_table(
            split_sheet,
            header_row=split_header_row,
            last_row=split_header_row + len(split_frame),
            widths=[30, 14, 17, 14, 20, 24, 20, 14],
            number_formats={
                2: "0",
                3: "0",
                4: "0",
                5: "0.0%",
                6: "0.0%",
                7: "0.0%",
                8: "0",
            },
            table_name="DataSplitTable",
            freeze_cell=f"B{split_header_row + 1}",
        )

    return output.getvalue()
