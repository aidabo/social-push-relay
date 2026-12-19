# Phase 0 security decisions

- Plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608`
- Task: `sns-relay-phase0` (G0)
- Status: **proposed design; no secret store or production identity provider selected**
- Reference index: [references.md](references.md)

## Decisions

1. **Tenant and identity are server-derived.** Consumer service credentials authenticate the calling system and tenant. Human operations require a verified identity plus tenant membership and role. Body-supplied `tenant_id` or `actor_id` is rejected with HTTP 422 `identity_field_forbidden`; role values are never trusted for authorization.
2. **Default deny.** Enforce the RBAC matrix in `rbac-matrix.md` on each request and again when the runner claims a job. Tenant-scoped database keys and predicates are required at every persistence boundary.
3. **Approval is immutable and non-self-approved.** Approval binds to the exact snapshot hash, media bytes, channel set, and destination account IDs. Changes invalidate approval. The author cannot approve their own submission.
4. **Secrets are references, not application data.** Store provider credentials in a dedicated secret manager or deployment secret facility. Database, queue, API response, audit, logs, images, ContentBundle, and Git contain references only. Resolve just in time for a provider call, keep in memory only for that call, and redact request/response bodies and authorization headers.
5. **Rotation, revocation, and deletion are explicit lifecycle operations.** Record metadata (provider, tenant/account binding, secret reference, created/rotated/revoked timestamps, actor), never the value. Revoke old provider grants during rotation where supported; test invalidation and recovery before production.
6. **Provider `unknown` is not retried automatically.** A timeout after possible provider acceptance enters reconciliation/manual review. Evidence may justify resolving the job as failed, but resolution never authorizes replay. Any later publish attempt requires fresh approval and a new idempotency key under the established contract.
7. **Only the API is externally exposed.** DB, queue, runner, and adapters have no host ports. OpenClaw is isolated and disabled unless its separate human-approval and security gate passes.

## Audit and retention proposal

Record actor/tenant, request ID, action, result, snapshot and media hashes, approval/account/job IDs, provider external ID or normalized error, retry/resolution action, and timestamps. Never record tokens, secret values, raw authorization headers, or unredacted provider payloads. Make audit records append-only at the application boundary and detect modification with a chained digest or equivalent integrity mechanism. Separate audit query permission by tenant; reserve cross-tenant operational access for explicitly authorized operators and audit that access.

Proposed starting retention is **365 days for audit metadata**, **30 days for redacted operational logs**, and **35 daily encrypted database restore points**, subject to legal/privacy review before production. These are internal planning defaults, not provider requirements or a legal determination. Backup retention is separate from audit and log retention; secret values must not be included in database backups. See [references.md](references.md) for the evidence boundary.

## Open decisions / gates

- Select a production secret manager and document access policy, backup/restore, rotation, revocation, and deletion evidence.
- Select consumer identity federation, tenant membership source, MFA/step-up requirements, and service-client authentication format.
- Validate applicable privacy, contractual, and legal retention requirements with the system owner.
- Name the operational owner and incident notification path before any production credentials are installed.
- Complete provider sandbox publishing and app-review/access checks before marking Instagram or Facebook Go.
- Keep RED No-Go and OpenClaw disabled until separately evidenced and approved.
