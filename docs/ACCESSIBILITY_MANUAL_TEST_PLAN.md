# Manual Accessibility and Assistive-Technology Test Plan — BankPropensity AI 2.3.36

**Status:** Test protocol prepared; human screen-reader and assistive-technology testing remains outstanding.  
**Automated checks:** Playwright + axe-core checks WCAG 2.0/2.1/2.2 A and AA tags on selected pages. Automated checks are not a WCAG conformance certification.

## 1. Test environment

Use a current supported desktop browser with a clean synthetic tenant. Record exact OS, browser build, assistive technology and version, display scaling, zoom, date, and tester.

Required minimum matrix:

| Platform | Browser | Assistive technology | Required |
|---|---|---|---|
| Windows 11 | Firefox | NVDA (current stable) | Yes |
| Windows 11 | Chrome or Edge | NVDA (current stable) | Yes |
| Windows 11 | Edge | Windows Narrator | Yes |
| macOS (where available) | Safari | VoiceOver | Recommended cross-platform check |
| Keyboard only | Firefox / Chrome / Edge | None | Yes |

Do not infer compatibility from a successful axe scan. Record results separately for each browser/AT combination.

## 2. Critical user journeys

1. Sign in, invalid credentials, session expiry, sign out and return to sign-in.
2. Workspace navigation, dataset collection and audit-event collection.
3. Upload a CSV/XLSX/TSV/JSON/JSONL/Parquet file; select a worksheet where applicable; correct validation errors; review profile.
4. Start supervised training, understand target/feature selection, wait for job status updates, and open the completed result.
5. Review the model card, registry version and lifecycle state; register, approve, promote, roll back and read lifecycle history.
6. Upload a comparison dataset and read the drift report, including the distinction between feature drift and labelled performance evidence.
7. Run single-record prediction and batch scoring; correct invalid fields and download CSV/XLSX/PDF reports.
8. Cancel a permitted job, handle permission denial, and confirm destructive deletion dialogs.
9. Navigate tables, charts, distributions, validation errors, warnings and empty states.

## 3. Manual test cases

### Keyboard and focus

- Complete each journey with keyboard only. Verify visible focus, logical order, no keyboard trap and no pointer-only operation.
- Verify skip link appears first and moves focus to the main content.
- Verify dialogs and confirmation surfaces move focus on open, constrain focus where appropriate, and return focus to the triggering control on close.
- Verify forms preserve user input when validation fails and move focus or announce the first actionable error.

### Screen-reader semantics

- Confirm each input has an accurate accessible name, required state, type, instructions and error association.
- Confirm heading levels and landmarks form a coherent page outline.
- Confirm tables expose header relationships and row/column context.
- Confirm buttons and links have unique, action-oriented names; icon-only controls expose labels.
- Confirm upload progress, job state changes, completion, drift alerts and validation failures are announced without requiring focus movement.
- Confirm charts have a textual summary or equivalent table; do not rely on color or visual position alone.
- Confirm model lifecycle status and registry event changes are announced and understandable.

### Visual and responsive accessibility

- Test actual browser zoom at 200% and 400%; do not substitute a narrower viewport or CSS transform.
- Confirm text resizing/reflow without two-dimensional page scrolling, clipped labels, overlapping controls or hidden actions.
- Check foreground/background contrast, focus indicator contrast, disabled/inactive states and error/success states.
- Test Windows High Contrast / forced-colors behavior.
- Verify color is never the sole distinction between chart series, model states, warning levels or form outcomes.
- Test reduced-motion preferences and ensure no essential information depends on animation.

## 4. Evidence capture

For each test, record:

| Field | Required evidence |
|---|---|
| Test case / journey | Unique identifier and page/control |
| OS / browser / AT | Exact names and versions |
| Steps | Keyboard/speech/navigation steps |
| Expected vs actual | Observable result, no assumptions |
| Result | Pass / Fail / Blocked / Not tested |
| Defect | Screenshot or short recording with sensitive data excluded; issue reference |
| Retest | Commit, environment and result |

Never record user passwords, live session cookies, customer data or personal information in accessibility evidence.

## 5. Exit criteria

- Every critical journey passes with keyboard-only operation.
- No Critical/High assistive-technology blocker remains.
- Dynamic updates and error states are announced and actionable.
- Actual 200% and 400% zoom/reflow checks pass at the supported browser matrix.
- Contrast, forced-colors and reduced-motion checks are reviewed.
- Each browser/AT combination has a completed evidence record and reviewer sign-off.

## 6. Current execution record

| Activity | Status |
|---|---|
| Playwright axe-core WCAG 2.0/2.1/2.2 A/AA checks | Automated CI coverage; selected pages only |
| Programmatic names for training/prediction/batch controls | Automated assertion coverage |
| Upload labels/help/error association and keyboard traversal | Automated browser coverage |
| 320/640/768/1024/1440 px overflow | Automated viewport checks |
| Actual 200% / 400% browser zoom | Not performed |
| NVDA + Firefox | Not performed |
| NVDA + Chrome/Edge | Not performed |
| Windows Narrator + Edge | Not performed |
| VoiceOver + Safari | Not performed |
| Contrast / forced-colors / reduced-motion manual review | Not performed |
| Human accessibility sign-off | Pending |
