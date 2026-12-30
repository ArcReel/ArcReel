# ArcReel Security Threat Model

The [security policy](../../SECURITY.md) defines supported deployments, versions, and private reporting. ArcReel is a self-hosted administrative application for one trusted operator. Authentication separates that operator from unauthenticated callers. Mutually untrusted users require a different authorization model.

This document records trust boundaries, existing controls, and how to assess a change. The historical security assessment ran on 2026-08-06 at commit `6fb9bb1ee9dc19cd45712b47220b3d2a3f1d8b98`. Control descriptions follow the implementation. Verified gaps and remediation details belong in private GitHub Security Advisories.

## Deployment profiles and severity modifiers

Security severity depends materially on service reachability and deployment context.

### Local-only profile

The service is bound to loopback or otherwise reachable only by the operator. Remote network likelihood is reduced, but malicious imports, prompt injection, compromised providers, browser same-origin attacks, parser denial of service, and local token theft remain relevant.

### Private remote profile

The service is reachable over a LAN, VPN, private tunnel, or authenticated reverse proxy. Authentication, TLS, proxy logs, internal-network SSRF, shared workstations, and accidental exposure become material.

### Internet-exposed profile

The service is reachable from the public Internet. This profile is not currently supported. Network-reachable findings are assessed at full severity. Authentication-disabled operation, anonymous project disclosure, active-content delivery, brute-force pressure, and misconfigured reverse proxies become high-priority concerns.

### Shared or multi-user profile

This profile is not currently supported. If mutually untrusted people use the same ArcReel instance, cross-user project access, default-user repositories, shared administrative API keys, project enumeration, and the absence of RBAC become high or critical concerns. Such use requires a new authorization model and a revised threat model.

## Sensitive assets

### Credentials and authentication material

- Provider API keys, access keys, secret keys, custom-provider secrets, and Vertex JSON credential files.
- Agent connection credentials (upstream API keys, OAuth state directories for Claude Code, Codex, Antigravity/Gemini, and Pi), third-party MCP server secrets stored in `SecretStore`, and any secrets injected into agent execution.
- JWT bearer tokens, `arc-` API keys, download tokens, authentication passwords, and token-signing secrets.
- Database, object-storage, and reverse-proxy credentials, signed object URLs, and deployment secrets.

### Project and user content

- Source manuscripts, scripts, prompts, project metadata, drafts, episode plans, and model-generated text.
- Character, scene, prop, product, reference-image, and reference-audio definitions.
- Generated images, videos, audio, thumbnails, project archives, and version history.
- Agent transcripts, MCP arguments, tool results, task outputs, and image content stored in an object bucket.

### Persistent system data

- `arcreel.db`, external SQL databases, WAL/SHM files, backups, snapshots, and migrations.
- Provider configuration, custom endpoints, task records, usage records, API-key hashes, and system settings.
- Server logs, reverse-proxy logs, exception traces, and diagnostic artifacts.

### Availability and financial assets

- CPU, memory, disk space, file descriptors, worker concurrency, native subprocess capacity, and network bandwidth.
- Provider quotas, rate limits, account balances, paid generation budgets, and externally running provider jobs.

### Runtime and host assets

- The application process and container filesystem.
- Bind-mounted project, log, environment, Vertex, and multi-engine CLI state data (`.claude`, `.codex`, `.gemini`, `.pi`).
- Host and private-network services reachable after an application, native-parser, sandbox, or container-boundary compromise.

## Threat actors and capabilities

### Anonymous network attacker

An unauthenticated caller can reach public endpoints, submit login attempts, inspect bootstrap and health behavior, request public files, and exercise any route accidentally omitted from centralized authentication. On an Internet-exposed instance, these actions can be automated continuously.

### Attacker with a stolen JWT or API key

A stolen login JWT or API key provides broad administrative access. Credential responses mask stored values, but both credential classes can change provider and Agent configuration. See [Authentication and authorization](#authentication-and-authorization) for the API-key management exception and [Secret handling](#secret-handling) for secret storage.

### Malicious content author or project supplier

A malicious party may supply manuscripts, prompts, source documents, media, project ZIP archives, project JSON, scripts, filenames, resource identifiers, and links intended to trigger resource exhaustion, stored active content, parser defects, path confusion, misleading state, or prompt injection.

### Prompt-injection adversary

Any content interpreted by the LLM may contain instructions designed to override operator intent. Sources include manuscripts, imported project data, model/provider responses, tool results, and generated text.

Prompt injection does not need to escape the sandbox to cause harm. It may abuse allowed capabilities to:

- Alter project state or metadata.
- Create misleading files or active content.
- Enqueue expensive generation.
- Delete, replace, or regenerate allowed assets.
- Disclose data that the current tool is legitimately permitted to read.
- Induce the operator to open an attacker-controlled resource or approve an unsafe action.

### Malicious or compromised provider

A configured AI provider, custom endpoint, or upstream service may return malicious text, malformed responses, internal URLs, oversized artifacts, slow streams, invalid media, or parser-targeting content. Providers are trusted recipients of submitted prompts and media, but their responses remain untrusted input to ArcReel.

### Operator or administrator

The operator controls environment variables, exposure, TLS, reverse proxies, provider definitions, credentials, base URLs, database selection, and Docker settings. Operator-selected endpoints are intentional administrative input, not anonymous attacker input. Findings must state whether exploitation requires an administrator, a stolen administrator token, or a compromised provider.

### Supply-chain attacker

A compromised Python package, Node package, container image, SDK, ffmpeg build, package registry, CI workflow, or base image may affect build or runtime integrity. This is production relevant but distinct from the normal remote-attacker model.

## Trust boundaries and principal data flows

| Boundary | Untrusted or sensitive data crossing it | Primary controls | Consequence of control failure |
|---|---|---|---|
| Browser → FastAPI API | Bearer tokens, project data, uploads, prompts, provider settings | Centralized FastAPI dependencies, Pydantic validation, route-specific checks | Unauthorized administrative actions, data modification, cost abuse |
| Browser → public/self-auth routes | Project paths, media paths, download tokens | Public-route allowlists, path confinement, purpose-bound token verification | Anonymous disclosure, token leakage, same-origin active content |
| FastAPI → database | Secrets, hashes, configuration, task and usage state | ORM parameterization, API masking, DB permissions | Credential and state disclosure, persistence tampering |
| FastAPI → project filesystem | Names, paths, archives, generated files, agent writes | Name normalization, `safe_join`, project locks, atomic writes, schema validation | Traversal, cross-project access, overwrite, persistent malicious content |
| FastAPI → external providers | Credentials, prompts, media, base URLs, job IDs | Authentication, provider registry, configured endpoints, path-specific HTTP timeouts | SSRF, secret forwarding, malformed responses, unexpected cost |
| Provider → ArcReel download/parser pipeline | URLs, response headers, media bytes | Shared guarded HTTP client where used, path-specific download budgets and limits, staged writes, downstream format checks | SSRF, memory/disk exhaustion, parser compromise |
| ArcReel → object storage → provider | Object-storage credentials, image bytes, scoped signed object URLs | Connection-bound object references, content digest checks on retrieval, provider access scoped to the signed object URL | Private image disclosure, lost or corrupted image data, misuse of storage credentials |
| Application → embedded agent engine subprocesses | LLM prompts, project working directory, per-session connection env, loopback MCP bearer token | 4-level permission mode (`approval-required` fail-closed when unsupported), explicit CLI absolute-path validation, denylist subprocess env scrubbing (`process_env.py`), short-lived creator-route-restricted `ARCREEL_API_TOKEN` | Sensitive-file access, cross-project access, command execution, prompt-injection abuse |
| Application → loopback session MCP (`127.0.0.1:<port>/mcp`) & `delegate_task` | LLM-selected structured arguments, revocable Bearer header | Token-bound session/project context, single-level delegation to configured targets under the parent permission ceiling, strict validation, project locks and revision checks | Unauthorized project mutation, unauthorized paid generation |
| Application → third-party MCP subprocesses | Third-party MCP credentials (`SecretStore` / `${ENV_VAR}`), stdio/HTTP traffic | Subprocess denylist strips `ARCREEL_*` internal tokens and media provider secrets before spawning agent/MCP processes | Third-party credential visibility to session CLI process (Phase 1); same-OS-user filesystem access |
| Application → bundled ffmpeg | Uploaded or provider-supplied media | Extension checks, argument-list subprocess invocation, `file`-only protocol whitelist on media probes, subprocess deadlines, selected lifecycle cleanup | Native-parser exploitation, CPU/I/O starvation, stuck workers |
| Container → host/private network | Bind mounts, capabilities, network identity | Default container security profile, mount scope, host permissions, application access controls | Expanded blast radius after process or container compromise |
| Reverse proxy/logging layer | Tokens, paths, query strings, forwarded headers | TLS, header policy, redaction, access-log configuration | Credential leakage, scheme confusion, unexpected exposure |

## Controls by trust boundary

### Authentication and authorization

`server/http/auth.py` and `server/http/render_downloads.py` provide:

- Default-on authentication.
- Fail-closed handling for a blank `AUTH_ENABLED` value.
- Generated administrative passwords when none is configured.
- Seven-day HS256 JWTs.
- Five-minute project download tokens for project archives and legacy unversioned Jianying downloads. These retain the caller’s subject, including the `apikey:` prefix for API keys.
- Single-use, five-minute render download tokens bound to a project, timeline, file type, version and export options. The authenticated client requests a new token for each download. Session authentication rejects all JWTs with a `purpose` claim.
- Random `arc-` API keys stored as SHA-256 hashes.
- API-key expiration checks and bounded cache behavior.

There is no account-level RBAC, scoped API key, MFA, JWT revocation list, centralized session inventory, or built-in login throttling. JWTs normally authorize the complete administrative surface. API keys authorize most business and configuration APIs but are rejected by API-key management endpoints. That distinction currently relies on `CurrentUserInfo.sub.startswith("apikey:")`, not on an explicit credential-type claim: because login JWT subjects copy `AUTH_USERNAME`, a configured username beginning with `apikey:` is also rejected by those endpoints.

**Route authorization is defined centrally in `server/app.py`.** A security review must combine:

1. Endpoint dependencies.
2. `APIRouter` dependencies.
3. `app.include_router(..., dependencies=[Depends(get_current_user)])` dependencies.
4. Endpoint-internal token verification.

The absence of a `CurrentUser` parameter in a route function does not establish that the route is unauthenticated. The built-in `providers.router` is currently protected by the centralized registration dependency.

Public routes include authentication bootstrap/login, project/global media delivery, `/health`, and `/agent-installation-guide.md`. Public media requests must resolve inside the allowed root. Files within that root return the same 404 whether absent or outside the media allowlist. Project files also need an allowed directory or the project-root style reference image. The media response carries `X-Content-Type-Options: nosniff`. See [ADR 0028](../adr/0028-media-access-boundaries.md). Self-authenticating routes are limited to the project and timeline export routes that verify a short-lived download token; event streams are ordinary protected routes consumed by the frontend through `fetch` with an `Authorization` header as documented in the same ADR.

### Remote MCP transport

The remote MCP endpoint is mounted at `/mcp` and enforces an `arc-` API key on every request through `ArcApiKeyVerifier`. `AUTH_ENABLED=false` does not grant it anonymous access, and login JWTs and download tokens are rejected.

The MCP SDK's DNS-rebinding protection is disabled (`TransportSecuritySettings(enable_dns_rebinding_protection=False)`), so ArcReel validates neither the `Host` nor the `Origin` header inside the MCP mount. A rebound request reaches the endpoint but carries no credential, because the API key is never held in a browser cookie or session, and receives 401. Host ownership is delegated to the reverse proxy and deployment topology. Cross-origin protection for browser MCP clients rests entirely on the application-level CORS allowlist described under [Browser, origins, and logging](#browser-origins-and-logging). Disabling the flag does not affect the SDK's `Content-Type` validation for POST requests.

The endpoint is not an OAuth resource server: it publishes no RFC 9728 protected-resource metadata, and its 401 response is a plain `Bearer` challenge without `resource_metadata`, so discovery-based clients are never sent into an OAuth flow that has no authorization server behind it. The `issuer_url` required by the SDK's `AuthSettings` is a placeholder that is never published.

### Secret handling

- API responses mask stored secrets. No route returns a stored provider or Agent connection `api_key` in plaintext. Creating an Agent connection from a custom provider copies that provider's key server-side; the key never passes through the client.
- The server fails fast when provider secrets are present in the parent process environment, preventing automatic inheritance by agent engine or third-party MCP child processes.
- Embedded agent subprocesses receive a scrubbed environment (`server/agent_runtime/process_env.py`) containing only the session's bound connection variables and, when authentication is enabled, the dedicated short-lived `ARCREEL_API_TOKEN` (4-hour session JWT) so the embedded Agent can call ArcReel's HTTP API for custom-endpoint adaptation. When authentication is enabled, creator-only routes reject the session token: writes to the MCP server registry, CLI status probes, CLI path and install management, Agent connection management, OAuth probes, account limit queries, and API key management. An Agent therefore cannot use these routes to persist a launch command or mint a general-purpose credential that outlives the token. Project export download tokens are the exception: one issued before the session token expires stays valid for its own short lifetime, but only downloads the project it was issued for and is not accepted as a bearer token. With `AUTH_ENABLED=false`, every request is the same anonymous user, management routes require no authentication, and these guarantees do not apply. They do not cover the Agent's local filesystem access in `full-access` mode, where tool calls run without approval.
- Known Phase 1 boundary for third-party MCP credentials: third-party MCP servers are injected directly into each engine session, so the credentials of the third-party MCP servers enabled for a session are visible to that session's CLI process environment. `server/agent_runtime/process_env.py` strips `ARCREEL_*` internal tokens and media provider secrets from inherited host variables before spawning engine or third-party MCP subprocesses, but the subprocess runs as the same OS user without kernel file-access restrictions and can read any file that user can read, including Vertex credential files. Isolating third-party credentials from the CLI process depends on the planned Phase 2 loopback relay, which keeps them on the server (see [ADR 0027](../adr/0027-agent-host-trust.md)).
- Vertex credential files are written with restrictive permissions where supported.

The database holds built-in provider, custom-provider, Agent, and object-storage credentials. Access to the database or its backups must be treated as access to stored credentials. API masking protects only response payloads.

### Project files, uploads, and archives

- Project names and asset names are normalized and validated.
- `safe_join` and `try_safe_join` provide root-containment checks.
- Project writes use locks, staged writes, atomic replacement, or rollback in important flows.
- Project schemas and imported data are validated and migrated.
- Media and source upload routes enforce supported extensions. Project imports and Vertex credential uploads validate content without requiring a matching original filename extension. Dedicated storyboard, shot-video, end-frame, and character reference-audio flows also enforce byte limits; general asset-image upload flows currently read the complete request without an explicit byte ceiling.

Public file routes apply media allowlists after path resolution, including when they retrieve a missing local working file from object storage. Remote content references and working files are defined in [ADR 0021](../adr/0021-material-retention.md).

Project ZIP import rejects these archive members:

- Absolute paths.
- Drive-letter absolute paths.
- `..` traversal members.
- Symbolic-link entries.
- Encrypted entries.

Extraction occurs in a temporary staging directory. Imported project data is repaired, migrated, and validated before installation. Overwrite installation includes rollback behavior. Archives carry content rather than live object-storage locations or credentials. See [ADR 0023](../adr/0023-portable-projects.md).

### Agent controls

ArcReel targets single-operator and small-team self-hosted deployments. The project write boundary relies on shared services and trusted local programs. For the 1.0 write and authorization boundaries, see [ADR 0001](../adr/0001-project-write-boundary.md) and [ADR 0019](../adr/0019-tool-risk-and-authorization.md).

- **4-level permission mode with fail-closed enforcement**: Sessions use an ordered permission enum (`approval-required` < `auto-accept-edits` < `auto` < `full-access`). Check the effective mode before delegating work. New sessions default to `auto`. Native auto review decides when available. Otherwise the embedded MCP endpoint asks before deletion or replacement. Session grants apply to a single risk category and expire when permissions tighten. If an engine cannot enforce `approval-required`, explicitly requesting `approval-required` fails closed and refuses to start. Under `full-access`, protecting authoritative project data relies on MCP domain tools, shared `AGENTS.md` instructions, and server-side project locks and revision checks rather than host-level filesystem sandboxing.
- **Explicit CLI path validation**: `lib/agent/cli_lifecycle.py` requires configured explicit CLI paths to be valid existing absolute paths and validates custom ACP commands as literal argv arrays without shell expansion. Configured local CLI executables are trusted operator-selected tools.
- **Loopback session MCP and delegation**: Embedded sessions call ArcReel tools over a loopback-only Streamable HTTP endpoint (`127.0.0.1`) authenticated via revocable `Authorization: Bearer` headers (never in URL paths). Only the main session can discover targets, delegate, check status or cancel its own tasks. It can select another configured engine and model, which sends the subtask and any data the child reads to that provider. Delegation has read-only tool risk and may incur model fees. The child cannot exceed the parent’s effective permission mode. Required approvals go to the parent. Third-party MCP servers require explicit opt-in per child. Cancellation revokes the child token and suppresses its completion wakeup. Connection probes mount no MCP servers. External material imports require a single-use upload ticket bound to the project, user and token fingerprint. **Residual boundary**: for opaque custom local ACP agents, ArcReel cannot strip host filesystem or shell capabilities intrinsic to that external executable; custom local ACP binaries are trusted operator-configured executables.
- **Subprocess environment isolation**: Media provider secrets are banned from the server environment and scrubbed from engine and third-party MCP subprocesses ([ADR 0017](../adr/0017-engine-and-session-binding.md)). When authentication is enabled, the embedded Agent receives a 4-hour creator-route-restricted session JWT (`ARCREEL_API_TOKEN`) for custom-endpoint adaptation; third-party MCP subprocesses never receive it ([ADR 0027](../adr/0027-agent-host-trust.md)). Signing-key rotation invalidates outstanding JWTs and all web sessions.

### Provider configuration and outbound requests

Authenticated administrators can configure supported provider URLs and custom endpoints. Providers can return media URLs and untrusted responses. Reviews must distinguish:

- Anonymous input.
- Administrator-supplied endpoints.
- Stolen-token control.
- Malicious or compromised provider responses.

Outbound requests must be assessed for private-address reachability, cloud metadata access, scheme handling, redirects, response limits, timeouts, and credential forwarding.

[The guarded artifact HTTP client](../../lib/backends/artifact_download_guard.py) checks schemes and metadata destinations at each hop, limits success and error bodies, and allows private-network connections needed by self-hosted providers. A pre-request DNS check does not pin the eventual connection. The shared client also covers submit, poll, and discovery paths where the endpoint or provider calls it directly. SDK calls and some dedicated probes use separate clients, so a review must verify which checks apply to the actual transport. Gemini video downloads, for example, have a separate wall-clock deadline and I/O timeouts in [the Gemini backend](../../lib/backends/video_backends/gemini.py).

Credential-bearing redirects use the scoped request helper where configured. Crossing origins drops rendered credentials and the request body. Media limits and temporary-file cleanup depend on the download entry point. See [the backend runtime](../../lib/backends/backend_runtime.py) and the backend in use.

### Browser, origins, and logging

- React escaping reduces ordinary DOM injection risk.
- Selected URL helpers restrict login return paths and image protocols.
- The frontend attaches explicit bearer headers to normal API calls.
- The bearer token is stored in `localStorage`.
- Model-controlled Markdown passes through `streamdown`. Validate raw HTML, dangerous URLs, and same-origin responses at each rendering entry point. Browser security headers provide a secondary defense. JavaScript executing in the ArcReel origin can access the bearer token in `localStorage`.

When `CORS_ORIGINS` is absent, empty, or contains `*`, ArcReel uses wildcard origins with credentials disabled. This does not independently bypass bearer authentication because an attacker-controlled origin does not know the token. The allowlist is parsed once in `server/http/cors_config.py` and applied by a single application-level `CORSMiddleware` that also wraps the `/mcp` mount; there is no MCP-specific origin list.

Application request logging records URL paths rather than complete query strings. Reverse proxies, ingress controllers, monitoring systems, and diagnostic middleware may still record query parameters.

### Media processing and workers

User-uploaded and provider-supplied media crosses into the bundled ffmpeg and worker execution. ArcReel invokes ffmpeg through an argument list and applies subprocess deadlines. Media probes limit ffmpeg to the `file` protocol. Extension and declared-size checks alone do not establish parser safety. Relevant threats include:

- Native parser vulnerabilities.
- Long-running or stuck subprocesses.
- CPU, memory, disk, and I/O exhaustion.
- Worker starvation.
- Cancellation and cleanup failure.
- Provider jobs continuing to run and incur cost after local failure.

### Deployment and container boundary

The current Docker deployment:

- Drops privileges from root to the non-root `arcreel` user (`uid=1000`) via `scripts/docker-entrypoint.sh` and `gosu` after normalizing mounted volume permissions, allowing all four Claude Code permission modes including `full-access` inside Docker. When ArcReel is explicitly run as root outside the official image, Claude Code disables only `full-access` (since Claude CLI prohibits `bypassPermissions` as root) while keeping `auto` enabled and surfacing a root-specific fallback notice. General delegated sessions inherit at most the parent’s effective permission level and route approval requests to the parent. Connection probe sessions (`role="probe"`) mount no MCP tools.
- Pre-bundles the standalone `pi` CLI binary in `/opt/pi` alongside Node.js so API-key-only deployments work out of the box without runtime binary downloads.
- Publishes port 1241.
- Uses Docker's default seccomp and AppArmor profiles without requiring `NET_ADMIN` or nested bubblewrap.
- Mounts the environment file, the data root (`projects`), and per-engine CLI state directories (`.claude`, `.codex`, `.gemini`, `.pi`). Logs and Vertex keys are part of the data root. See the [default](../../deploy/docker-compose.yml) and [PostgreSQL](../../deploy/production/docker-compose.yml) deployment definitions.

## Severity calibration

Severity combines impact, exploitability, authentication requirements, user interaction, and deployment reachability.

### Critical

Use Critical for conditions such as:

- Unauthenticated administrator-equivalent access on a reachable deployment.
- Unauthenticated extraction, replacement, or exfiltration of provider or agent credentials.
- Arbitrary host/application-root file read or write, remote code execution, or sandbox escape with access to sensitive mounts.
- Reliable same-origin script execution that steals administrator credentials without meaningful user interaction.
- Unauthenticated SSRF to cloud metadata or sensitive internal services, especially where runtime identity or stored credentials are involved.

### High

Use High for conditions such as:

- Anonymous disclosure of complete private project content on a remotely reachable deployment.
- Plausible prompt-injection or imported-content chains that produce same-origin active content and require operator interaction.
- Authenticated or stolen-token traversal outside the active project.
- Cross-project read/write or bypass of protected agent workflows.
- Administrative/custom-provider SSRF in a cloud or sensitive private network.
- Provider-controlled responses capable of exhausting the application process or host.
- Severe archive or parser exhaustion in a shared or untrusted-upload deployment.

### Medium

Use Medium for conditions such as:

- Missing login rate limits in a remote deployment.
- JWT or API-key exposure through query-string logging.
- Authenticated ZIP-bomb or media-parser denial of service in the single-admin model.
- Plaintext provider secrets where database compromise is a separate prerequisite.
- Missing CSP or browser hardening that increases the impact of another flaw.
- Deployment weaknesses that require a material operator mistake but do not independently bypass bearer authentication.

### Low

Use Low for conditions such as:

- Health, authentication-status, or version information disclosure without a useful exploit chain.
- Masked configuration metadata.
- Wildcard CORS with credentials disabled where protected APIs still require an unknown bearer token.
- Cosmetic redirect behavior constrained to local paths.
- Generic CSRF claims that require cookie authentication when the application uses explicit bearer tokens.
- Multi-tenant authorization concerns in a strictly single-operator deployment, unless mutually untrusted users are actually present.

## Reviewing a change

1. Identify the attacker, the asset, and the deployment assumptions. Distinguish anonymous calls, stolen credentials, untrusted files, prompt injection, provider responses, and trusted operator selections.
2. Trace the relevant trust boundary from source to consumer. Check authentication, normalization, validation, storage, response or execution, and any required user interaction.
3. Resolve route authorization from the registered application. For file delivery, also verify the exact allowed resource, resolved path, MIME handling, cache policy, and token binding.
4. On outbound paths, check destination and redirect handling, credential forwarding, deadlines, and actual body limits in the client that performs the request.
5. For archives, uploads, and media, review path containment and resource use separately. Consider member count, expanded size, path depth, parser time, concurrency, and failure cleanup.
6. For Agent capabilities, verify permission-mode enforcement (`approval-required` fail-closed when unsupported), explicit CLI path validation, loopback session MCP bearer/role scoping (including denial of nested delegation), and subprocess environment denylist scrubbing as applicable. Allowed tool use can still alter or disclose data and incur costs.
7. Label evidence as `Confirmed`, `Conditional`, `Needs validation`, or `Architectural risk`. Report the root cause with its consequences. Use the private advisory process for verified gaps and compare against existing advisories before reporting.

## Reassessment triggers

Rebuild or materially revise this threat model when ArcReel:

- Adds real users, invitations, roles, teams, public sharing, or tenant-specific data.
- Introduces cookie authentication, OAuth/OIDC, refresh tokens, or browser session cookies.
- Changes centralized route registration or adds public/self-authenticating routers.
- Adds public project sharing, signed media URLs, external embeds, or new downloadable file types.
- Changes agent tools, permission modes, CLI lifecycle or explicit path guards, loopback MCP capabilities or Phase 2 relay, subprocess environment isolation, or cross-platform skill projection.
- Adds a provider protocol, custom endpoint type, upload path, webhook, URL-fetching feature, or provider-returned artifact type.
- Changes archive structure, import/export behavior, accepted source formats, or media parsers.
- Moves credentials to a different store, adds encryption, changes database deployment, introduces backup automation, or changes how object-storage credentials, references, or signed URLs are issued and used.
- Changes Docker users, capabilities, security profiles, bind mounts, or server/agent process separation.
- Makes Internet exposure a first-class supported deployment mode.
