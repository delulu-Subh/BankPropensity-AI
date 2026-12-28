"""Programmatic decision-support PDF reporting with full XML escaping and safe wrapping."""

from __future__ import annotations

from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    KeepTogether,
    ListFlowable,
    ListItem,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

MAX_CELL_TEXT = 240


def _safe_text(value: Any, *, max_len: int = MAX_CELL_TEXT) -> str:
    text = str(value if value is not None else "-")
    # Strip control characters that break ReportLab's XML parser.
    text = "".join(ch if (ch >= " " or ch in "\t\n") else " " for ch in text)
    if len(text) > max_len:
        text = text[: max_len - 1] + "…"
    return escape(text)


def _cell(value: Any, style: ParagraphStyle, *, max_len: int = MAX_CELL_TEXT) -> Paragraph:
    return Paragraph(_safe_text(value, max_len=max_len), style)


def _build_multitask_decision_report(
    metadata: dict[str, Any],
    bundle: dict[str, Any],
) -> bytes:
    task_type = str(bundle.get("task_type"))
    multiclass = task_type == "multiclass_classification"
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title="BankPropensity AI - Task-aware model validation report",
        author="BankPropensity AI",
    )
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="TaskSmallNote",
            parent=styles["BodyText"],
            fontSize=8,
            leading=11,
            textColor=colors.HexColor("#44545e"),
        )
    )
    styles.add(
        ParagraphStyle(
            name="TaskSection",
            parent=styles["Heading2"],
            textColor=colors.HexColor("#183b56"),
            spaceBefore=10,
            spaceAfter=6,
        )
    )
    cell_style = ParagraphStyle(
        name="TaskTableCell",
        parent=styles["BodyText"],
        fontSize=7.5,
        leading=9.5,
        splitLongWords=True,
        wordWrap="CJK",
    )
    cell_bold = ParagraphStyle(
        name="TaskTableCellBold",
        parent=cell_style,
        fontName="Helvetica-Bold",
    )

    task_label = "Multiclass classification" if multiclass else "Regression"
    target_name = bundle.get("target_column", "Unknown")
    champion = bundle.get("champion_name", "Unknown")
    split = bundle.get("split", {})
    story = [
        Paragraph("BankPropensity AI", styles["Title"]),
        Paragraph(
            f"{task_label} - Model Validation and Decision-Support Report",
            styles["Heading2"],
        ),
        Paragraph(
            f"Generated: {_safe_text(bundle.get('created_at', 'Not recorded'))}",
            styles["TaskSmallNote"],
        ),
        Spacer(1, 5 * mm),
        Paragraph("Executive summary", styles["TaskSection"]),
        Paragraph(
            f"The validation-selected model is <b>{_safe_text(champion)}</b>. "
            f"It predicts the outcome represented by target <b>{_safe_text(target_name)}</b>. "
            "Model scores are statistical predictions, not causal effects, guarantees, "
            "or autonomous decisions.",
            styles["BodyText"],
        ),
        Spacer(1, 3 * mm),
        Paragraph("Dataset and evaluation design", styles["TaskSection"]),
    ]
    split_rows = [
        [
            _cell("Source dataset", cell_bold),
            _cell(metadata.get("filename", "Uploaded dataset"), cell_style),
        ],
        [_cell("Task type", cell_bold), _cell(task_label, cell_style)],
        [_cell("Target", cell_bold), _cell(target_name, cell_style)],
        [_cell("Validation-selected champion", cell_bold), _cell(champion, cell_style)],
        [
            _cell("Train / validation / test rows", cell_bold),
            _cell(
                f"{int(split.get('train_rows', 0)):,} / "
                f"{int(split.get('validation_rows', 0)):,} / "
                f"{int(split.get('test_rows', 0)):,}",
                cell_style,
            ),
        ],
        [
            _cell("Validation strategy", cell_bold),
            _cell(split.get("method", "Not recorded"), cell_style),
        ],
        [
            _cell("Random state", cell_bold),
            _cell(split.get("random_state", "Not recorded"), cell_style),
        ],
    ]
    story.append(
        Table(
            split_rows,
            colWidths=[52 * mm, 118 * mm],
            style=TableStyle(
                [
                    ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf2f7")),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e0e8")),
                    ("PADDING", (0, 0), (-1, -1), 6),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            ),
        )
    )

    story.extend(
        [
            Spacer(1, 4 * mm),
            Paragraph("Held-out test performance", styles["TaskSection"]),
        ]
    )
    if multiclass:
        headers = [
            "Model",
            "Accuracy",
            "Balanced accuracy",
            "Macro precision",
            "Macro recall",
            "Macro F1",
            "Macro ROC-AUC",
            "Log loss",
        ]
        keys = [
            "accuracy",
            "balanced_accuracy",
            "macro_precision",
            "macro_recall",
            "macro_f1",
            "macro_roc_auc_ovr",
            "log_loss",
        ]
    else:
        headers = [
            "Model",
            "MAE",
            "RMSE",
            "Median AE",
            "R-squared",
            "MAPE (%)",
        ]
        keys = ["mae", "rmse", "median_absolute_error", "r2", "mape_pct"]
    metric_rows = [[_cell(header, cell_bold) for header in headers]]
    for model_name, values in bundle.get("test_metrics", {}).items():
        metric_rows.append(
            [
                _cell(model_name, cell_style, max_len=80),
                *[
                    (
                        f"{float(values[key]):.3f}"
                        if values.get(key) is not None
                        else "N/A"
                    )
                    for key in keys
                ],
            ]
        )
    widths = (
        [40 * mm, 18 * mm, 23 * mm, 20 * mm, 20 * mm, 16 * mm, 20 * mm, 16 * mm]
        if multiclass
        else [48 * mm, 24 * mm, 24 * mm, 24 * mm, 24 * mm, 24 * mm]
    )
    story.append(
        Table(
            metric_rows,
            colWidths=widths,
            repeatRows=1,
            style=TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#183b56")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e0e8")),
                    ("FONTSIZE", (0, 0), (-1, -1), 7),
                    ("PADDING", (0, 0), (-1, -1), 5),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    (
                        "ROWBACKGROUNDS",
                        (0, 1),
                        (-1, -1),
                        [colors.white, colors.HexColor("#f6f8fa")],
                    ),
                ]
            ),
        )
    )

    champion_metrics = bundle.get("champion_test_metrics", {})
    if multiclass:
        labels = champion_metrics.get("class_labels", [])
        matrix = champion_metrics.get("confusion_matrix", [])
        story.extend(
            [
                Spacer(1, 4 * mm),
                Paragraph("Per-class test performance", styles["TaskSection"]),
            ]
        )
        class_rows = [[
            _cell("Class", cell_bold),
            _cell("Precision", cell_bold),
            _cell("Recall", cell_bold),
            _cell("F1", cell_bold),
            _cell("Support", cell_bold),
        ]]
        for item in champion_metrics.get("per_class", []):
            class_rows.append(
                [
                    _cell(item.get("class", "-"), cell_style),
                    f"{float(item.get('precision', 0)):.3f}",
                    f"{float(item.get('recall', 0)):.3f}",
                    f"{float(item.get('f1', 0)):.3f}",
                    int(item.get("support", 0)),
                ]
            )
        story.append(
            Table(
                class_rows,
                colWidths=[54 * mm, 29 * mm, 29 * mm, 29 * mm, 29 * mm],
                repeatRows=1,
                style=TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#edf2f7")),
                        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e0e8")),
                        ("PADDING", (0, 0), (-1, -1), 5),
                    ]
                ),
            )
        )
        if labels and matrix:
            story.extend(
                [
                    Spacer(1, 4 * mm),
                    Paragraph("Champion confusion matrix", styles["TaskSection"]),
                ]
            )
            matrix_rows = [
                [_cell("Actual / predicted", cell_bold)]
                + [_cell(label, cell_bold) for label in labels]
            ]
            for index, row in enumerate(matrix):
                matrix_rows.append(
                    [_cell(labels[index], cell_bold)]
                    + [int(value) for value in row]
                )
            story.append(
                Table(
                    matrix_rows,
                    repeatRows=1,
                    style=TableStyle(
                        [
                            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#edf2f7")),
                            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e0e8")),
                            ("FONTSIZE", (0, 0), (-1, -1), 7),
                            ("PADDING", (0, 0), (-1, -1), 4),
                        ]
                    ),
                )
            )
    else:
        story.extend(
            [
                Spacer(1, 4 * mm),
                Paragraph("Champion error summary", styles["TaskSection"]),
            ]
        )
        error_rows = [
            [_cell("Metric", cell_bold), _cell("Held-out test value", cell_bold)],
            [_cell("Mean absolute error", cell_bold), f"{champion_metrics.get('mae', 0):.4f}"],
            [_cell("Root mean squared error", cell_bold), f"{champion_metrics.get('rmse', 0):.4f}"],
            [
                _cell("Median absolute error", cell_bold),
                f"{champion_metrics.get('median_absolute_error', 0):.4f}",
            ],
            [
                _cell("R-squared", cell_bold),
                (
                    f"{float(champion_metrics['r2']):.4f}"
                    if champion_metrics.get("r2") is not None
                    else "N/A"
                ),
            ],
            [
                _cell("MAPE (non-zero actual values)", cell_bold),
                (
                    f"{float(champion_metrics['mape_pct']):.2f}%"
                    if champion_metrics.get("mape_pct") is not None
                    else "N/A"
                ),
            ],
        ]
        story.append(
            Table(
                error_rows,
                colWidths=[86 * mm, 84 * mm],
                style=TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#edf2f7")),
                        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e0e8")),
                        ("PADDING", (0, 0), (-1, -1), 5),
                    ]
                ),
            )
        )

    story.extend(
        [
            Spacer(1, 4 * mm),
            Paragraph("Top model features", styles["TaskSection"]),
        ]
    )
    feature_rows = [
        [_cell("Feature", cell_bold), _cell("Share of total importance", cell_bold)]
    ]
    for item in bundle.get("importance_by_model", {}).get(bundle.get("champion_name"), [])[:15]:
        feature_rows.append(
            [
                _cell(item.get("feature", "-"), cell_style, max_len=120),
                f"{float(item.get('relative_pct', 0.0)):.1f}%",
            ]
        )
    story.append(
        Table(
            feature_rows,
            colWidths=[120 * mm, 50 * mm],
            repeatRows=1,
            style=TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#183b56")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e0e8")),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                    ("PADDING", (0, 0), (-1, -1), 4),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            ),
        )
    )
    story.extend(
        [
            Spacer(1, 5 * mm),
            Paragraph("Validation and interpretation", styles["TaskSection"]),
            Paragraph(
                _safe_text(
                    bundle.get(
                        "validation_assumptions",
                        "Validation split details not recorded.",
                    )
                ),
                styles["BodyText"],
            ),
            Paragraph(
                "Feature importance describes model association and reliance, not causal "
                "effects. Review prediction-time availability, temporal drift, subgroup "
                "performance, and the real-world costs of prediction error before using "
                "these estimates in operational decisions.",
                styles["BodyText"],
            ),
        ]
    )
    document.build(story)
    return buffer.getvalue()


def build_decision_report(metadata: dict[str, Any], bundle: dict[str, Any]) -> bytes:
    """Create a task-appropriate model-validation and governance report as PDF bytes."""
    if bundle.get("task_type", "binary_classification") != "binary_classification":
        return _build_multitask_decision_report(metadata, bundle)
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title="BankPropensity AI - Model Decision-Support Report",
        author="BankPropensity AI",
    )
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="SmallNote",
            parent=styles["BodyText"],
            fontSize=8,
            leading=11,
            textColor=colors.HexColor("#44545e"),
        )
    )
    styles.add(
        ParagraphStyle(
            name="Section",
            parent=styles["Heading2"],
            textColor=colors.HexColor("#183b56"),
            spaceBefore=10,
            spaceAfter=6,
        )
    )
    cell_style = ParagraphStyle(
        name="TableCell",
        parent=styles["BodyText"],
        fontSize=7.5,
        leading=9.5,
        splitLongWords=True,
        wordWrap="CJK",
    )
    cell_bold = ParagraphStyle(
        name="TableCellBold",
        parent=cell_style,
        fontName="Helvetica-Bold",
    )

    generated_at = _safe_text(metadata.get("created_at", bundle.get("created_at", "Not recorded")))
    champion_name = _safe_text(bundle.get("champion_name", "Unknown"))
    target_column = _safe_text(bundle.get("target_column", "Unknown"))

    story = [
        Paragraph("BankPropensity AI", styles["Title"]),
        Paragraph(
            "Customer Propensity - Model Validation and Decision-Support Report",
            styles["Heading2"],
        ),
        Paragraph(f"Generated: {generated_at}", styles["SmallNote"]),
        Spacer(1, 5 * mm),
        Paragraph("Executive summary", styles["Section"]),
        Paragraph(
            f"The selected model is <b>{champion_name}</b>. "
            "It estimates propensity to subscribe to the banking product represented "
            f"by target column <b>{target_column}</b>. "
            "Scores are statistical prediction estimates for prioritisation support, "
            "not causal uplift estimates, guarantees, or autonomous decisions.",
            styles["BodyText"],
        ),
        Spacer(1, 3 * mm),
        Paragraph("Dataset and split", styles["Section"]),
    ]
    split = bundle["split"]
    split_data = [
        [
            _cell("Source dataset", cell_bold),
            _cell(metadata.get("filename", "Uploaded dataset"), cell_style),
        ],
        [_cell("Rows used", cell_bold), _cell(bundle.get("row_count", "-"), cell_style)],
        [_cell("Target", cell_bold), _cell(bundle.get("target_column", "-"), cell_style)],
        [_cell("Positive class", cell_bold), _cell(bundle.get("positive_label", "-"), cell_style)],
        [_cell("Negative class", cell_bold), _cell(bundle.get("negative_label", "-"), cell_style)],
        [
            _cell("Train / validation / test", cell_bold),
            _cell(
                f"{split['train_rows']:,} / {split['validation_rows']:,} / {split['test_rows']:,}",
                cell_style,
            ),
        ],
        [_cell("Random state", cell_bold), _cell(split["random_state"], cell_style)],
    ]
    story.append(
        Table(
            split_data,
            colWidths=[48 * mm, 122 * mm],
            style=TableStyle(
                [
                    ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf2f7")),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e0e8")),
                    ("PADDING", (0, 0), (-1, -1), 6),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            ),
        )
    )

    story.extend([Spacer(1, 4 * mm), Paragraph("Held-out test performance", styles["Section"])])
    headers = [
        "Model",
        "Accuracy",
        "Balanced accuracy",
        "Precision",
        "Recall",
        "F1",
        "ROC-AUC",
        "PR-AUC",
    ]
    header_style = ParagraphStyle(
        name="MetricsTableHeader",
        parent=cell_bold,
        fontSize=6.2,
        leading=7.0,
        textColor=colors.white,
        alignment=1,
    )
    rows = [[_cell(header, header_style) for header in headers]]
    for model_name, metrics in bundle["test_metrics"].items():
        rows.append(
            [
                _cell(model_name, cell_style, max_len=80),
                *(
                    f"{metrics[key]:.3f}" if metrics.get(key) is not None else "N/A"
                    for key in (
                        "accuracy",
                        "balanced_accuracy",
                        "precision",
                        "recall",
                        "f1",
                        "roc_auc",
                        "pr_auc",
                    )
                ),
            ]
        )
    performance = Table(
        rows,
        repeatRows=1,
        colWidths=[45 * mm, 17 * mm, 27 * mm, 17 * mm, 15 * mm, 12 * mm, 16 * mm, 16 * mm],
    )
    performance.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#183b56")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e0e8")),
                ("FONTSIZE", (0, 0), (-1, -1), 7),
                ("PADDING", (0, 0), (-1, -1), 5),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f6f8fa")]),
            ]
        )
    )
    story.append(performance)

    champion_metrics = bundle["champion_test_metrics"]
    cm = champion_metrics["confusion_matrix"]
    story.extend(
        [
            Spacer(1, 4 * mm),
            Paragraph("Selected model - test-set detail", styles["Section"]),
            Paragraph(
                f"Decision threshold: <b>{champion_metrics['threshold']:.3f}</b>. "
                f"Brier score: {champion_metrics['brier_score']:.4f}; "
                f"log-loss: {champion_metrics['log_loss']:.4f}.",
                styles["BodyText"],
            ),
        ]
    )
    confusion_table = Table(
        [
            ["Actual / predicted", "Predicted negative", "Predicted positive"],
            ["Actual negative", cm["tn"], cm["fp"]],
            ["Actual positive", cm["fn"], cm["tp"]],
        ],
        colWidths=[48 * mm, 54 * mm, 54 * mm],
        style=TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#edf2f7")),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e0e8")),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                ("PADDING", (0, 0), (-1, -1), 4),
            ]
        ),
    )
    story.append(confusion_table)

    feature_rows = [["Feature", "Share of total importance"]]
    for item in bundle["importance_by_model"].get(bundle["champion_name"], [])[:12]:
        feature_rows.append(
            [
                _cell(item.get("feature", "-"), cell_style, max_len=120),
                f"{float(item.get('relative_pct', 0.0)):.1f}%",
            ]
        )
    feature_table = Table(
        feature_rows,
        colWidths=[125 * mm, 45 * mm],
        repeatRows=1,
        style=TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#183b56")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e0e8")),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                ("PADDING", (0, 0), (-1, -1), 3),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        ),
    )
    story.append(PageBreak())
    story.append(Paragraph("Top model features", styles["Section"]))
    story.append(KeepTogether([feature_table]))

    story.extend(
        [
            Paragraph("Interpretation and operational review", styles["Title"]),
            Paragraph("How to read the metrics", styles["Section"]),
            Paragraph(
                "<b>Precision</b> is the share of predicted positive customers who were "
                "positive in the test set. <b>Recall</b> is the share of actual positive "
                "customers that were identified. <b>Balanced accuracy</b> averages recall "
                "across the positive and negative classes. <b>F1</b> balances precision and "
                "recall. <b>ROC-AUC</b> describes ranking across thresholds; <b>PR-AUC</b> is "
                "reported as average precision. <b>Brier score</b> and <b>log-loss</b> "
                "measure probability error; lower values are better. Feature percentages "
                "represent each feature's share of total model importance across all "
                "predictors, not only the displayed subset.",
                styles["BodyText"],
            ),
            Paragraph("Interpretability and causal limits", styles["Section"]),
            Paragraph(
                "Propensity scores estimate outcome correlation under historical data; "
                "they are NOT causal uplift or incremental treatment-effect estimates. "
                "For linear models, local contributions are additive on the log-odds scale. "
                "Categorical global-importance rows aggregate one-hot levels and do not have "
                "one universal positive or negative coefficient direction. "
                "For random forests, local explanations show one-feature-at-a-time "
                "sensitivity against a training reference row.",
                styles["BodyText"],
            ),
            Paragraph("Review before operational use", styles["Section"]),
            ListFlowable(
                [
                    ListItem(
                        Paragraph(
                            "Confirm a lawful basis, purpose limitation, access controls, "
                            "retention, and secure storage for customer data.",
                            styles["BodyText"],
                        )
                    ),
                    ListItem(
                        Paragraph(
                            "Review sensitive attributes and proxy variables; assess "
                            "subgroup error and calibration with adequate sample sizes.",
                            styles["BodyText"],
                        )
                    ),
                    ListItem(
                        Paragraph(
                            "Verify every predictor is known at the moment the customer "
                            "would be scored; remove post-outcome leakage.",
                            styles["BodyText"],
                        )
                    ),
                    ListItem(
                        Paragraph(
                            "Run out-of-time validation, monitor data and performance "
                            "drift, and define retraining and rollback criteria.",
                            styles["BodyText"],
                        )
                    ),
                    ListItem(
                        Paragraph(
                            "Keep a qualified human in the decision loop. Do not use "
                            "propensity scores as the sole basis for consequential "
                            "financial decisions.",
                            styles["BodyText"],
                        )
                    ),
                ],
                bulletType="bullet",
                leftIndent=14,
                bulletFontSize=7,
            ),
        ]
    )

    def footer(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#52616b"))
        canvas.drawString(
            18 * mm,
            10 * mm,
            "BankPropensity AI - Confidential customer data must remain under org controls",
        )
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
