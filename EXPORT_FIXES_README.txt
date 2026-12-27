BankPropensity AI v2.3.18 - Export and Interpretability Fixes

Contents
- src/bankpropensity/modeling/exports.py
- src/bankpropensity/modeling/trainer.py
- src/bankpropensity/reporting.py
- src/bankpropensity/web.py
- src/bankpropensity/jobs.py
- src/bankpropensity/templates/model.html
- tests/test_model_workflow.py

Changes
1. Reworks the three-sheet Excel metrics workbook with an executive summary, clear
   table headers, sensible column widths, wrapped text, frozen panes, filters,
   consistent number formats, print settings, and importance data bars.
2. Adds balanced accuracy to the PDF model comparison and wraps its table headers
   to prevent overlap.
3. Stops collapsing opposing one-hot categorical coefficients into one misleading
   positive/negative global direction. Categorical importance remains aggregated,
   but the workbook and model page explicitly state that no single direction applies.
   Numeric/boolean linear coefficients retain their standardized-scale direction;
   tree-model importance remains unsigned.
4. Corrects legacy v2.3.18 model bundles at export/display time using the original
   numeric/categorical feature schema, even when older stored importance records
   contain the previous misleading summed categorical sign.
5. Passes dataset metadata to both direct and worker-generated Excel exports.
6. Adds regression tests for categorical direction, legacy model bundles, workbook
   structure, number formats, tables and frozen panes.

Apply
- Stop the v2.3.18 web process and worker first.
- Back up the seven target files, then extract this ZIP into the existing
  C:\Users\<user>\BankPropensity-v2.3.18\BankPropensity-AI project root.
- This is a source-only overlay. It does not contain or modify instance/, the SQLite
  database, model artifacts, signing keys, .env, or .venv. No DB migration is required.
- Run Ruff, the full pytest suite and pip check on the Windows v2.3.18 environment
  before restarting web/worker.

Verification performed in the patch workspace
- Focused model workflow tests: 10 passed.
- Python compileall on changed modules/tests: passed.
- Manual 100-character Ruff line-length check on changed Python files: passed.
- Excel exporter output imported, inspected and rendered with artifact_tool; all three
  worksheets rendered and the values/feature directions were inspected.
- PDF report rendered and visually reviewed in a PDF renderer; comparison table
  includes balanced accuracy without overlapping headers.
- Full project test suite and Ruff were not run in this patch workspace because the
  required Flask/Ruff executables are not available there. Run those gates locally.
