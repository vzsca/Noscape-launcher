# Noscape Launcher

A self-hostable control plane for managing independent Dockerized services and bots.

## Project status

**Early development — Core API and first local browser UI.** The Core provides a loopback-only FastAPI API for manifest discovery, Docker lifecycle management, installation, release discovery, update, rollback and deployment history. A separate local browser UI now covers the first operational workflows.

## Architecture

- **Core API:** Python 3.12 and FastAPI.
- **Runtime:** Docker Engine.
- **UI:** separate browser frontend served locally by `noscape-ui`; it communicates through a narrow proxy and does not own Docker logic.
- **Distribution:** versioned container images published to GitHub Container Registry (GHCR).
- **Persistence:** SQLite deployment metadata and named Docker volumes for bot data.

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

1. The Core must not depend on a graphical interface.
2. Managed bots remain independent applications and must run without the launcher.
3. The Core manages containers through the Docker Engine API; it does not execute bot code itself.
4. Secrets and runtime data must never be baked into container images.
5. The Docker socket is a privileged interface. The API and UI bind to loopback by default and must not expose Docker control to an untrusted network.
6. Updates must preserve persistent data and use immutable image tags or digests.

## Included bot manifests

The catalogue is stored in `manifests/`. Each JSON file is validated by the Core before it is exposed to the UI. A manifest may set `installable: false` with an `availability_note` while a bot's first container release is pending; the UI displays the status and the API refuses installation until the release is available. Keep manifests synchronized with the corresponding bot repositories. `noscape-bot-3` is currently listed as pending its first GHCR release.

## Project layout

- `src/noscape_core/`: API, Docker adapter, manifest registry and deployment services.
- `src/noscape_ui/`: local static UI server and frontend assets.
- `manifests/`: trusted bot deployment contracts.
- `tests/`: Core unit/integration tests and UI server tests.
