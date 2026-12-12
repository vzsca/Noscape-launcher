# Noscape Launcher

A self-hostable control plane for managing independent Dockerized services and bots.

## Project status

**Early development — Core foundation.** The repository is being bootstrapped. No production deployment or bot integration is available yet.

## Planned architecture

- **Core API:** Python 3.12 and FastAPI.
- **Runtime:** Docker Engine.
- **UI:** separate frontend, to be implemented after the Core API and bot integration contract are validated.
- **Distribution:** versioned container images published to GitHub Container Registry (GHCR).
- **Persistence:** explicit configuration and state directories; container data must survive container replacement.

## Development principles

1. The Core must not depend on a graphical interface.
2. Managed bots remain independent applications and must run without the launcher.
3. The Core manages containers through the Docker Engine API; it does not execute bot code itself.
4. Secrets and runtime data must never be baked into container images.
5. The Docker socket is a privileged interface. The API binds to loopback by default and must not expose Docker control to an untrusted network.
6. Updates must preserve persistent data and use immutable image tags or digests.

## Planned milestones

1. Core API and Docker runtime abstraction.
2. Adapt v-bot and .exe to the Core contract.
3. Complete the launcher UI and operational workflows.
4. Add the content bot and publish versioned images/releases.

See the project documentation as it is added during development.

## Integration documentation

- [Qwark bot-management contract](docs/integration/qwark-control-contract.md) — proposed future integration, API boundaries, legacy `.exe` compatibility, permissions, secrets, statistics and logs.
