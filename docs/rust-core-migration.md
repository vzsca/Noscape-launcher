# Rust Core migration plan

## Why a selective migration

The UI is already a small local static server and the frontend is plain HTML/CSS/JavaScript. Rewriting those pieces in Rust would add maintenance cost without improving the product materially. Rust is reserved for backend responsibilities where strong types, async I/O and a single deployable service are valuable.

## Target ownership

| Responsibility | Target |
| --- | --- |
| Versioned HTTP API | Rust / Axum |
| Docker Engine adapter | Rust / Bollard |
| Manifest parsing and policy validation | Rust / Serde |
| Deployment state and history | Rust / SQLx / SQLite |
| Install, configure, update and rollback orchestration | Rust / Tokio |
| GitHub Releases client | Rust / Reqwest |
| Static UI server / proxy | Python, unchanged initially |
| Frontend | HTML, CSS and JavaScript |
| Development tooling and packaging | Python initially |

## Current implementation

The Rust branch currently serves these compatible routes:

- `GET /api/v1/health`
- `GET /api/v1/bots`
- `GET /api/v1/bots/{bot_id}`
- `GET /api/v1/bots/{bot_id}/deployment`
- `GET /api/v1/bots/{bot_id}/history?limit=20`
- `GET /api/v1/bots/{bot_id}/releases?include_prereleases=false`
- `POST /api/v1/bots/{bot_id}/install`
- `POST /api/v1/bots/{bot_id}/configuration`
- `POST /api/v1/bots/{bot_id}/update`
- `POST /api/v1/bots/{bot_id}/rollback`
- `GET /api/v1/containers`
- `POST /api/v1/containers/{container_id}/start`
- `POST /api/v1/containers/{container_id}/stop`
- `POST /api/v1/containers/{container_id}/restart`
- `GET /api/v1/containers/{container_id}/logs?tail=200`

The manifest reader validates the existing JSON contract, ignores symlinks/non-JSON files, rejects duplicate IDs, and returns deterministic bot ordering. Docker listing is filtered by the Noscape ownership label; individual actions and log reads re-inspect ownership before operating on a container. The log tail is bounded.

The Rust installation flow validates environment input, pulls the manifest-approved image, verifies its repository digest, creates the container using the immutable image ID, creates and verifies bot-owned named volumes, applies container hardening, and waits for a required Docker HEALTHCHECK before persisting deployment state.

The first update and rollback flows are now implemented. Updates preserve declared environment values unless overridden, reject unknown settings, verify the existing deployment labels and exact named-volume mount contract, create a digest-pinned candidate, stop the old container only after candidate creation, and keep the previous container stopped for rollback after the candidate passes its health gate. If startup fails, the candidate is force-removed and the previous container is restarted. If SQLite persistence fails after a successful update, the Core attempts to remove the candidate and restart the previous deployment.

Rollback verifies both containers against their persisted bot/version/digest labels, refuses an unexpectedly running previous container, stops the current deployment, starts the previous one, and records the rollback atomically. If activation or persistence fails, it attempts to restore the prior current deployment. Failed cleanup or recovery is logged and surfaced rather than silently treated as success. Mutating operations use per-bot non-blocking locks.

The dedicated Rust Docker Integration workflow now runs the compiled Rust Core against a real Docker Engine. It builds two disposable versioned images in a local registry and a loopback Releases fixture, then verifies install, health gating, managed container operations, logs, version update, rollback, SQLite history-write failure recovery and persistence across Core process restart. It does not publish test images to GHCR. Candidate-cleanup failure and restoration failure injection remain outstanding. The Python Core remains the production path for the UI. No proxy switch or production cutover has happened.

## Compatibility and security requirements

Preserve the existing /api/v1 contract: health, bot catalogue/details, install/configuration, releases/update, rollback, deployment snapshot/history, managed container listing, start/stop/restart and bounded logs.

Preserve the existing deployment safety rules:
- only trusted local manifests are installable
- only exact ghcr.io/vzsca image references are accepted
- resolve and pin image digests before container creation
- only Noscape-owned containers and named volumes may be operated on
- no host bind mounts, privileged mode, host networking, published ports or Docker socket mounts
- drop Linux capabilities, enable no-new-privileges, set PID limits and init
- never persist or return runtime environment secrets
- serialize mutating operations per bot
- retain rollback and volume-layout protections
- preserve the SQLite schema and API response fields

## Stages

1. **Foundation and container parity (implemented; CI green):** Rust crate, loopback configuration, Docker connectivity, manifest validation, health, catalogue, managed container listing/actions/logs.
2. **Persistence and release reads (implemented; CI green):** current deployment, history, atomic state/history writes, allowlisted GitHub Releases discovery.
3. **Deployment engine (implemented; deeper failure-injection coverage pending):** installation, configuration/version update and rollback are ported with image digest verification/pinning, named-volume ownership checks, security options, health gates, per-bot serialization, stopped previous-container retention and recovery attempts. Real Docker E2E covers successful update/rollback and a SQLite history-write failure that verifies candidate cleanup and restoration of the previous running container.
4. **Contract parity (in progress):** restore the configuration route, honor the requested stable release version, align install/update/rollback response payloads and install status, and match missing-catalogue behavior. Remaining work: run shared request/response and error-status fixtures against both implementations, including Docker error mapping.
5. **Docker integration (successful lifecycle/update/rollback and SQLite-write recovery implemented):** add failure injection for candidate cleanup failure and restoration failure, and extend recovery verification for Docker daemon errors.
6. **UI cutover:** change the Python proxy target only after complete endpoint parity and integration tests pass.
7. **Retirement:** remove Python Core and its dependencies only after a stable release and tested rollback path.

## Non-goals

Do not rewrite the frontend or static UI server. Do not change bot manifests or bot container runtime languages as part of this migration. Do not enable remote/LAN access; both Core and UI remain loopback-only until a separate authentication/security design exists.
