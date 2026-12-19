# Proposed Phase 0 RBAC matrix

- Plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608`
- Task: `sns-relay-phase0` (G0)
- Status: **design proposal; consumer identity federation and tenant role mapping remain unverified**
- Reference index: [references.md](references.md)

All permissions are scoped to one authenticated tenant. `tenant_id` and `actor_id` are derived from verified credentials/identity, never trusted from request fields. Cross-tenant resources return 404; same-tenant permission denials return 403. The API must not reveal whether another tenant's object exists.

| Action | Staff | Owner | Administrator | Super Editor | System runner |
|---|---:|---:|---:|---:|---:|
| Create/edit draft before submission | Yes | Yes | Yes | Yes | No |
| Submit a draft for approval | Yes | Yes | Yes | Yes | No |
| View tenant job status and audit summaries | Yes | Yes | Yes | Yes | Own jobs only |
| Manage provider accounts and credential references | No | Yes | Yes | Yes | Resolve approved reference only |
| Grant/revoke tenant user roles | No | Yes | Yes | No (least-privilege boundary) | No |
| Final approve a submitted snapshot | No | Yes | Yes | Yes | No |
| Approve own submitted snapshot | **Never** | **Never** | **Never** | **Never** | No |
| Execute an approved child job | No | No | No | No | Yes |
| Read or export secret values | No | No | No | No | No (resolve in-memory through secret store boundary) |
| Change job outcome / resolve `unknown` | No | Yes, with reason and evidence | Yes, with reason and evidence | Yes, with reason and evidence | No |

## Required enforcement

- Check tenant membership and role on every API operation; do not authorize from client-supplied `actor_id`, role, or tenant.
- Bind approval to tenant, verified approver, immutable snapshot hash, media-byte hashes, destination account IDs, and the selected channels. Any change requires a new approval.
- Reject self-approval even when the author also has an approver role.
- Restrict credential reference creation, replacement, and revocation to Owner/Administrator/Super Editor. The application never returns the secret value.
- Runner claims only a job whose tenant, approval, destination account, and credential reference agree in the database. Runner cannot approve, edit, or resolve an unknown provider outcome.
- Require reason, actor, evidence/provider lookup, and audit event for a privileged manual `unknown` resolution. Resolution does not itself imply permission to retry.
- Apply MFA to human approvers and account managers when the consumer identity provider supports it; enforce CSRF protection for cookie-authenticated browser requests and strong service authentication for API clients. Exact federation and step-up policy is a deployment decision still open.
