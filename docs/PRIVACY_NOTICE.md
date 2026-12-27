# Public Demo Privacy Notice

**Effective date:** 27 December 2026

This notice describes the current free BankPropensity AI portfolio demo. It is a plain-language transparency notice, not a jurisdiction-specific legal privacy policy or a data-processing agreement.

## Data processed

When a visitor uses the demo, CSV/XLSX files are uploaded to and processed on the application server for validation, profiling, model training, customer scoring, and report generation. The service may temporarily store source files, filenames, dataset metadata, aggregate profile statistics, trained model artifacts, job status, prediction results, and generated exports in the visitor's isolated guest workspace.

A signed browser-session cookie reconnects the visitor to that workspace. The demo does not require an email address or visitor account. Clearing the cookie may make the old workspace inaccessible.

The application uses the client's IP address for rate limiting and stores a deterministic SHA-256 digest in guest-creation audit events. New guest-creation events do not retain the raw IP field in the audit row. This digest is pseudonymous, not anonymous: candidate IP addresses can potentially be tested against it.

## Purpose and hosting

Data is processed to provide the requested analytics, maintain workspace separation, prevent abuse, and troubleshoot failures. The public Render Blueprint is configured for the Singapore region. The hosting provider may separately process connection and infrastructure metadata under its own service terms.

Uploaded data is processed on the server. HTTPS protects network transport to the hosted service. The application encrypts stored dataset contents and metadata, trained model artifacts and metadata, generated exports, and staged batch inputs using authenticated AES-256-GCM file encryption. The encryption key is separate from the session and model-signing keys and is shared by the web and worker processes. The key must remain available and stable; losing it makes encrypted files unreadable.

## Retention and deletion

Guest retention is measured from last browser activity. The application refreshes a database-backed last-activity timestamp for active guest sessions. When a workspace has been inactive for 24 hours, the background worker disables it and removes the uploaded dataset files, model files, exports, staged batch inputs, and job payload/result references. Cleanup runs periodically while the demo worker is operating.

The SQLite database itself is not encrypted by the application and contains workspace identities, audit history, job metadata, and model/operational metadata. Minimal append-only audit history and database deletion-status metadata may remain after file cleanup. The free Render filesystem is ephemeral; data may be lost earlier after spin-down, restart, or redeployment. No backup or restoration guarantee is provided.

Dataset/model delete actions remove associated stored files when successful. They do not promise immediate removal of all audit records, hosting logs, or infrastructure-level copies.

## Sensitive data

Do not upload bank customer records, personal information, credentials, confidential business data, payment details, regulated information, or any dataset that requires guaranteed confidentiality, retention, residency, or deletion controls. This is a portfolio demonstration, not a secure data room or contracted processor.

## Contact and scope

This is a personal open-source portfolio project, not a separately incorporated service. No dedicated private privacy-request channel, data-processing agreement, service-level agreement, or formal support commitment is currently provided. General questions may be raised in the public [GitHub issue tracker](https://github.com/delulu-Subh/BankPropensity-AI/issues); do not post personal information, uploaded files, or confidential details there.

This notice describes the demo as currently configured. It is not legal advice and does not certify that the service is suitable for processing personal or regulated data.
