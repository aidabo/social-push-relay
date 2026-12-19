# Proposed single-node operations targets

- Plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608`
- Task: `sns-relay-phase0` (G0)
- Status: **planning proposal only; not a production commitment**
- Reference index: [references.md](references.md)

| Measure | Proposed initial target | Notes / required evidence |
|---|---|---|
| API availability | 99.5% monthly, excluding planned maintenance | Single-node Compose has no high availability; report actual availability and maintenance separately. |
| Accepted-job durability | RPO 15 minutes maximum | Encrypted, automated database backup at least every 15 minutes; verify backup age and alert when stale. Queue delivery is recoverable from the database outbox. |
| Service recovery | RTO 4 hours | Restore database and Compose services from documented backup; run a quarterly restore drill before production. |
| Queue dispatch | 95% of accepted jobs dispatched within 2 minutes while healthy | Alert when oldest pending outbox/job exceeds 5 minutes. This does not guarantee provider publication time. |
| Provider timeout | Per-provider adapter timeout; initial default 30 seconds, then `unknown` if acceptance is ambiguous | Matches the current runner default. Validate per endpoint and media type before production. Never blindly replay an ambiguous publish. |
| Backup retention | 35 daily restore points, encrypted | Audit/log retention is separately proposed in `security-decision.md`; secrets are external and are not backed up with the DB. |
| Incident response | Page/email on-call route to be named before production | No operational owner or notification endpoint is currently configured; this is a release blocker. |

Targets above are a starting proposal for a single-node deployment, not a claim that the system currently meets them. Before production, the service owner must accept or replace the targets, name an on-call owner, and verify restore time, data loss, alert delivery, and provider reconciliation through drills. Production HA, multi-region recovery, and provider-specific publication SLAs are outside this single-node gate.
