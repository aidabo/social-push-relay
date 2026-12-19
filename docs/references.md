# Phase 0 reference materials

- Plan: `plan-interview-3f0d5ed3-1e58-459d-b0e8-fa751e3a5608`
- Evidence checked: 2026-12-19
- Scope: provider feasibility, permission review, token lifecycle, rate limits, and browser-adapter security.

The links below point to provider or product-owner documentation. Provider capabilities and access rules can change; verify them again when an account is onboarded and before enabling a production adapter. The decisions based on these references are summarized in [provider-feasibility.md](provider-feasibility.md), [security-decision.md](security-decision.md), and [channel-go-no-go.md](channel-go-no-go.md).

| Ref | Owner / document | URL | Used for |
|---|---|---|---|
| META-IG-LOGIN | Meta for Developers — Instagram API changelog | <https://developers.facebook.com/docs/instagram/platform/instagram-api/changelog/> | Instagram Login host and exact permission name (`instagram_business_content_publishing`); Page-link requirement differs from Facebook Login configuration. |
| META-IG-LOGIN-GUIDE | Meta for Developers — Instagram API with Instagram Login | <https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/> | Instagram Login setup and product-specific account prerequisites. |
| META-IG-PUBLISH | Meta for Developers — Instagram Login Content Publishing | <https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/content-publishing> | Publishing workflow, supported content, professional-account requirements. Confirm current requirements during implementation. |
| META-IG-POSTMAN | Meta — Official Instagram API Postman collection | <https://www.postman.com/meta/instagram/collection/6yqw8pt/instagram-api> | Executable examples and current token/configuration setup for publishing and account operations. |
| META-PAGE-FEED | Meta for Developers — Page Feed reference | <https://developers.facebook.com/docs/graph-api/reference/page/feed/> | Page publishing endpoint, Page access token, `pages_manage_posts`, and Page `CREATE_CONTENT` task. |
| META-APP-REVIEW | Meta for Developers — App Review introduction | <https://developers.facebook.com/docs/resp-plat-initiatives/app-review/introduction> | Permission/feature review, development-mode limits, and required review demonstration. |
| META-RATE | Meta for Developers — Graph API rate limits | <https://developers.facebook.com/docs/graph-api/overview/rate-limiting/> | Pages API and Instagram API rate-limit behavior; do not assume one fixed global quota. |
| META-TOKEN | Meta for Developers — Access-token debugging | <https://developers.facebook.com/docs/facebook-login/guides/access-tokens/debugging/> | Token expiry/revocation metadata and handling invalidation before nominal expiry. |
| XHS-SHARE | Xiaohongshu — Share Open Platform | <https://agora.xiaohongshu.com/> | Public platform state; the page currently reports access as paused. |
| XHS-SCOPE | Xiaohongshu — OAuth scopes | <https://openaccount.xiaohongshu.com/docs/scope> | `write_notes` is publishing permission, listed as internal testing and limited to specially approved scenarios. |
| XHS-API | Xiaohongshu — API reference | <https://openaccount.xiaohongshu.com/docs/api-reference> | Publicly documented OAuth/API surface and token lifecycle; does not establish general production note-publishing access. |
| OC-BROWSER | OpenClaw — Managed browser | <https://docs.openclaw.ai/browser> | Dedicated managed browser profile and browser-control surface. |
| OC-SECURITY | OpenClaw — Browser security | <https://docs.openclaw.ai/gateway/security/browser-control> | Risks from signed-in browser sessions, isolated-profile recommendation, and untrusted downloads. |

## Interpretation limits

- Documentation review is not proof that this project has a Meta app, approved permissions, eligible target accounts, or a successful sandbox publish.
- Public Xiaohongshu documentation does not prove that a particular partner cannot obtain access. The No-Go applies to general automated production publishing in this release absent written approval and a successful authorized integration.
- Proposed retention periods and single-node SLO/RPO/RTO values in this Phase 0 package are internal starting points, not provider requirements or legal advice. They need acceptance by the eventual service owner and applicable privacy/legal review.
