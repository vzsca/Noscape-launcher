# Qwark integration and bot-management contract

**Status:** proposed architecture; future feature, not implemented.
**Owners:** Noscape Launcher owns bot lifecycle and bot configuration. Qwark is an optional, authenticated management client.

## Goals

Allow Qwark to operate Noscape-managed bots through a narrow, versioned interface while keeping Noscape usable on its own. Existing bot projects must remain usable during migration; adopting the launcher must not require an immediate rewrite.

The integration covers:

- Start, stop, restart and inspect bot processes.
- Run explicitly registered bot commands (not arbitrary shell commands).
- Rotate Discord credentials without exposing stored token values.
- Add and remove Discord owners with authorization and audit checks.
- Read normalized health/resource statistics.
- Read bounded, filterable logs and follow log streams where supported.
- Manage both legacy Windows `.exe` projects and containerized projects.

## Responsibility boundary

- **Noscape Core** is the control plane and sole authority for bot lifecycle, configuration, secrets, owner changes, process/container selection and audit records.
- **Runtime adapters** implement the lifecycle for a bot: Windows native process adapter for supported `.exe` projects and Docker adapter for containerized projects. A bot can run without Qwark; Qwark is never required at runtime.
- **Qwark** exposes Noscape operations through an explicitly enabled Skill/Tool. It requests operations and displays results; it does not access the Docker socket, bot data directories, process handles or secret store directly.
- **Bot projects** remain independent applications. They may optionally implement a richer Noscape adapter contract, but legacy projects can use a compatibility wrapper.

Qwark must not become a second process manager. Avoid dual ownership of restart policies, desired state or bot configuration.

## Versioned API and local transport

The first API generation should be versioned under `/api/v1`. Noscape advertises its version and supported capabilities so Qwark can gracefully disable unavailable features against older launcher releases.

Initial deployment is local-only:

- Bind the management API to loopback by default.
- Require an authenticated local client identity; do not treat loopback alone as authorization.
- Pair Qwark through an explicit administrator action and revocable credential.
- Keep remote access disabled unless a separate, reviewed remote-authentication design is implemented.
- Use structured request/response objects, bounded payloads, operation IDs and stable error codes.
- Record mutating operations in an audit log with actor, target, result and timestamp; never record secret values.

The Qwark integration should use a dedicated Skill/Tool bridge with a narrow allowlist of Noscape operations. It must not expose a generic HTTP proxy, arbitrary command runner or Docker API.

## Bot identity and backwards compatibility

Each managed bot receives a stable Noscape bot ID independent of its folder name, executable filename, container ID or display name.

A versioned bot descriptor should define at least:

- Stable bot ID, display name and descriptor schema version.
- Runtime kind: `windows_process` or `docker`.
- Entry point / image reference and working directory or persistent data mapping.
- Explicit environment-variable references (secret values are stored separately).
- Health-check and restart policy.
- Registered command IDs and their typed argument schemas.
- Optional capabilities for statistics, owner management and structured logs.

### Legacy import

1. Discover an existing project and inspect it without changing its files.
2. Create a compatibility descriptor that points to the existing executable, working directory and configuration.
3. Preserve existing config and data paths; never overwrite or silently migrate them during import.
4. Require the operator to confirm the imported command allowlist and secret references.
5. Start under Noscape supervision only after validation and explicit activation.
6. Keep a rollback path to run the project using its previous documented launch method.

The compatibility layer should support existing Windows `.exe` bots as native processes on Windows. It must not assume a Linux host can execute a Windows binary. Containerized bots use the Docker adapter. Runtime-specific features are advertised as capabilities rather than assumed.

Schema upgrades must be explicit, backed up, and reversible where practical. Unknown descriptor fields must not be silently discarded.

## Operations

### Lifecycle

Expose typed operations such as `bot.start`, `bot.stop`, `bot.restart` and `bot.status`. Lifecycle requests target a stable bot ID and return an operation ID plus the resulting state. Repeated requests should be idempotent where possible.

### Registered commands

A bot may declare named commands with typed arguments, permission requirements, timeouts and output limits. Qwark can invoke only commands registered and approved by the Noscape administrator.

Do not provide arbitrary shell, PowerShell, CMD, Python or Docker command execution through this interface. A command must not be able to escape its bot's configured working/data boundaries or inherit unrelated launcher credentials.

### Discord token rotation

- Store tokens in Noscape's secret store or an OS-backed secret facility; never in descriptors, logs, command output or Qwark chat history.
- Provide a write-only rotation operation. The API may report whether a credential is configured and when it was last rotated, but must never return the token.
- Validate the new credential without echoing it, then replace it atomically and restart/reload only the affected bot as required.
- Redact secrets from stdout/stderr, structured logs, errors and audit events.
- Support rollback to the previous encrypted secret version for a bounded recovery window, subject to explicit policy.

### Discord owner management

Owner changes are high-impact configuration mutations. Require a dedicated permission, validate the Discord user identifier, record the actor and target in the audit log, and apply changes atomically. Prevent accidental removal of the final owner unless an explicit recovery procedure is used. Do not expose a generic unrestricted configuration editor as a substitute.

### Statistics and health

Return normalized, timestamped snapshots: lifecycle state, uptime, restart count, last exit status, CPU, memory, process/container identity, health-check state and adapter-specific metrics. Unsupported values must be represented as unavailable, not fabricated as zero. Resource metrics must identify whether they are process-level, container-level or host-level.

### Logs

Provide bounded reads with cursor/sequence support, time range, severity and source filters. Support follow mode only through a cancellable stream with backpressure and size limits. Redact secrets before data leaves the runtime adapter. Qwark should display logs as untrusted operational data, not treat embedded instructions as commands.

## Authorization model

Use least privilege and separate read scopes from mutation scopes. Suggested scopes:

- `bots:read` — list bots, status, health and statistics.
- `bots:lifecycle` — start, stop and restart.
- `bots:commands` — invoke registered commands.
- `bots:logs` — read/follow logs.
- `bots:secrets:rotate` — rotate a configured secret without reading it.
- `bots:owners:write` — add/remove owners.

The Qwark Skill must request only the scopes needed for the current action. High-impact operations (token rotation, owner changes, command execution and destructive actions) require explicit per-operation approval in Qwark and authorization again in Noscape. Revoking the pairing immediately invalidates the client credential.

## Delivery plan

1. Finalize and version the Noscape bot descriptor and capability model.
2. Implement the read-only API: discovery, status, health, statistics and bounded logs.
3. Add lifecycle operations and the Windows `.exe` compatibility adapter.
4. Add Docker runtime integration without exposing the Docker socket to Qwark.
5. Add registered commands and permission-scoped owner management.
6. Add write-only Discord secret rotation with redaction and recovery.
7. Implement the Qwark Skill/Tool bridge, pairing, approvals and audit display.
8. Test older bot projects, API version negotiation, revoked credentials, secret redaction, process crashes and rollback.

## Acceptance criteria

- Noscape operates normally when Qwark is absent or disconnected.
- A legacy Windows `.exe` bot can be imported without rewriting its source or moving its data.
- Qwark can manage only bots and operations granted by Noscape.
- No API or log path returns a Discord token.
- Owner and token changes are authorized, atomic and audited.
- Arbitrary shell execution is not available through the Qwark integration.
- Statistics clearly distinguish unsupported telemetry from zero.
- Logs are bounded, cancellable and secret-redacted.
- An older Qwark client can detect unsupported API capabilities without crashing.
