# Noscape Launcher

A self-hostable control plane for managing independent bots and services across supported runtimes.

## Project status

**Early development — Core API and first local browser UI.** The current foundation provides a loopback-only FastAPI Core, a separate local browser UI, manifest discovery, Docker lifecycle management, installation, release discovery, updates, rollback and deployment history. A Rust Core implementation is being developed and validated separately; the Python Core/UI remain available during that transition.

## Architecture

Noscape is designed around one Core exposed through three first-party interfaces:

- **Web UI:** the classic graphical control panel for daily administration.
- **CLI:** a planned terminal interface for local administration, scripts and automation.
- **HTTP API:** the versioned integration surface under `/api/v1`, used by the Web UI, CLI and external clients.

All interfaces share the same Core services, authorization rules and source of truth. They do not implement separate bot-management logic.

**Qwark** is an optional external client. It will primarily use the authenticated API and may use a constrained CLI bridge for explicitly approved local workflows. Noscape remains fully usable without Qwark.

See [docs/architecture/interfaces.md](docs/architecture/interfaces.md) for the complete interface and integration architecture, and [docs/integration/qwark-control-contract.md](docs/integration/qwark-control-contract.md) for the bot-management contract.

## Quick start

From the repository root, install the package:

```bash
python -m pip install -e ".[dev]"
```

Start both services with one command:

```bash
noscape-launcher
```

Open [http://127.0.0.1:4173](http://127.0.0.1:4173).

For a split deployment, run `noscape-core` and `noscape-ui` in separate terminals.

See [docs/ui.md](docs/ui.md) for UI operation and [docs/deployment.md](docs/deployment.md) for Docker deployment behavior.

## Development principles

1. The Core must not depend on a graphical interface or a particular client.
2. Managed bots remain independent applications and must run without the launcher.
3. The Core delegates runtime operations to the appropriate adapter; clients never access Docker or process control directly.
4. Secrets and runtime data must never be baked into container images or exposed through API/CLI output.
5. The management API and UI bind to loopback by default. Do not expose them to an untrusted network without Core-level authentication and authorization.
6. Updates must preserve persistent data and use immutable image tags or digests.
7. Web UI, CLI and API must enforce the same authorization and audit policy.

## Included bot manifests

The catalogue is stored in `manifests/`. Each JSON file is validated by the Core before it is exposed to the UI. A manifest may set `installable: false` with an `availability_note` while a bot's first container release is pending; the UI displays the status and the API refuses installation until the release is available. Keep manifests synchronized with the corresponding bot repositories.

## Project layout

- `src/noscape_core/`: API, runtime adapters, manifest registry and deployment services.
- `src/noscape_ui/`: local static UI server and frontend assets.
- `manifests/`: trusted bot deployment contracts.
- `tests/`: Core unit/integration tests and UI server tests.
- `docs/architecture/interfaces.md`: shared Web UI, CLI, API and Qwark architecture.
