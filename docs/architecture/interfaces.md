# Noscape interfaces and shared control plane

**Status:** target architecture. The Web UI and HTTP API exist in the current foundation; the standalone CLI and Qwark client are planned integrations.

## Goal

Noscape exposes one bot-management system through three first-party interfaces:

1. **Web UI** — the classic graphical control panel for everyday administration.
2. **CLI** — a terminal interface for local administration, scripting and automation.
3. **HTTP API** — the stable, versioned integration surface used by external clients, including Qwark.

All three interfaces operate on the same Noscape Core and the same domain services. They must never implement separate bot lifecycle, configuration, deployment or authorization logic.

Qwark is an optional external client of this control plane. It can use the API as its primary integration and, where explicitly configured, invoke the Noscape CLI through a constrained command bridge.

## Architecture

```text
                       Administrator
                      /      |      \
                     v       v       v
                 Web UI     CLI    Qwark
                    |        |       |
                    |        +---+   |
                    v            |   v
              HTTP API <---------+  API client
                    |
                    v
               Noscape Core
          (domain services + policy)
                    |
             Runtime adapters
               /         \
              v           v
       Native process    Docker
       (Windows .exe)   containers
```

The diagram represents logical boundaries, not a requirement that every component run in a separate process.

### Web UI

The Web UI remains the normal graphical administration experience. It consumes the versioned Core API through the existing same-origin proxy. It may present dashboards, bot details, lifecycle controls, configuration workflows, logs, statistics, owner management, token rotation, deployment history and settings as those capabilities become available.

The UI is a client only: it must not access Docker directly or maintain a second source of truth.

### CLI

The CLI provides an explicit local terminal interface for administrators, scripts and automation. It must call the same Core services as the Web UI rather than reimplementing business logic.

Proposed command groups (illustrative; not all are implemented):

```sh
noscape bot list
noscape bot status <bot-id>
noscape bot start <bot-id>
noscape bot stop <bot-id>
noscape bot restart <bot-id>
noscape bot logs <bot-id> --follow
noscape bot stats <bot-id>
noscape bot command <bot-id> <registered-command>
noscape bot owner add <bot-id> <discord-user-id>
noscape bot owner remove <bot-id> <discord-user-id>
noscape bot token rotate <bot-id> discord
```

CLI requirements:

- Provide human-readable output by default and stable machine-readable output with `--output json`.
- Support `--no-color`, predictable exit codes and actionable error messages.
- Use explicit bot IDs and typed arguments; do not infer a target from the current directory.
- Connect to the local Core API by default. A direct in-process mode is acceptable only if it calls the same domain services and enforces the same policy.
- Never accept arbitrary shell text as a bot command. Bot-specific commands must be declared, typed and approved in the bot descriptor.
- Prompt for confirmation on high-impact operations; support a deliberate non-interactive mode for automation with explicit authorization.
- Never print stored secret values. Token rotation must read input securely and send it as a write-only secret operation.

### HTTP API

The API is the official, stable integration contract. It is versioned under `/api/v1` and exposes structured request/response schemas, stable error codes, capability discovery and bounded payloads.

The API is the preferred integration for Qwark and other external tools because it provides typed operations, explicit authorization scopes and predictable responses without parsing terminal output.

The API must remain usable independently of the Web UI and CLI.

## Qwark integration

Qwark is an optional client, not part of Noscape's runtime or control plane.

### Preferred path: API

A Qwark Skill/Tool connects to a paired Noscape instance, discovers its API version and capabilities, and calls only the operations allowed by the granted scopes. It should use API responses directly instead of scraping the Web UI or parsing human-oriented terminal output.

### Optional path: CLI bridge

Where a local CLI integration is useful, Qwark may invoke a documented Noscape subcommand through a dedicated bridge. The bridge must:

- Invoke a fixed executable and a validated argument vector; never concatenate user text into a shell command.
- Allow only documented command IDs and typed arguments.
- Prefer `--output json` and validate the returned schema.
- Apply the same authentication, authorization, audit and confirmation policy as the API.
- Enforce execution timeouts, output-size limits and cancellation.
- Redact secrets and treat bot output/logs as untrusted data.
- Never expose a general-purpose shell, PowerShell, CMD, Python or Docker command runner.

The CLI bridge is a compatibility/automation path, not a way to bypass API permissions. If an operation is not authorized by Noscape, invoking it through the CLI must not make it available to Qwark.

### Authorization and approval

- Pair each Qwark installation explicitly and issue a revocable client credential.
- Grant least-privilege scopes independently for read, lifecycle, logs, registered commands, owner changes and secret rotation.
- Require explicit per-operation approval in Qwark for sensitive mutations; Noscape independently authorizes the request.
- Record mutations in the Noscape audit log. Never log Discord tokens or other secret values.
- Keep remote access disabled by default; loopback binding alone is not authentication.

## Shared operations and runtime boundary

The Core owns stable bot identity, desired state, configuration, deployment state, authorization, secrets and audit records. Runtime adapters perform the actual work.

The first runtime adapters are:

- **Windows native process adapter:** supervises supported legacy `.exe` bots on Windows without requiring an immediate source rewrite.
- **Docker adapter:** manages containerized bots and their persistent data.

The Web UI, CLI and Qwark must not talk directly to process handles, bot data directories or the Docker socket. They request operations from the Core, which checks ownership and capabilities before delegating to the correct adapter.

A bot may advertise optional capabilities such as statistics, registered commands, structured logs and owner management. Interfaces must hide or report unsupported capabilities rather than pretending every bot supports them.

## Delivery sequence

1. Keep the current Web UI and versioned API as the first working interfaces.
2. Stabilize shared Core service contracts and capability discovery.
3. Add a CLI that calls those same services, with JSON output and documented exit codes.
4. Extend the API with authenticated pairing, scopes and audit records before exposing it to Qwark.
5. Add the Qwark API Skill/Tool integration.
6. Add the optional constrained CLI bridge for approved local workflows.
7. Validate that the same operation produces equivalent results and authorization decisions through Web UI, CLI and API.

## Acceptance criteria

- The Web UI, CLI and API share one Core and one source of truth.
- No interface implements its own Docker/process lifecycle logic.
- The API remains usable without the Web UI or CLI.
- The CLI supports human and stable JSON output and does not provide arbitrary shell execution as a bot-management feature.
- Qwark can use the API without requiring the CLI to be installed.
- If the CLI bridge is enabled, it uses fixed commands and typed arguments and cannot bypass API authorization.
- Noscape remains fully usable when Qwark is disconnected or absent.
- Sensitive operations are authorized and audited regardless of which interface initiated them.
