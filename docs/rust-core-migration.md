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
| GitHub Releases client | Rust / Reqwest in a later step |
| Static UI server / proxy | Python, unchanged initially |
| Frontend | HTML, CSS and JavaScript |
| Development tooling and packaging | Python initially |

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

1. Foundation: crate, configuration, Docker connectivity, manifest model/validation, SQLite schema, health endpoint.
2. Contract parity: port API schemas and error mappings; run identical JSON contract tests against both implementations.
3. Read-only Docker operations: managed container listing, inspection and bounded logs.
4. Deployment engine: install/configure/update/rollback with per-bot serialization and failure recovery.
5. Release discovery: migrate the allowlisted GitHub Releases client.
6. UI cutover: change the Python proxy target only after complete endpoint parity and integration tests.
7. Retirement: remove Python Core and dependencies only after a stable release and tested rollback path.

## Non-goals

Do not rewrite the frontend or static UI server. Do not change bot manifests or bot container runtime languages as part of this migration. Do not enable remote/LAN access; both Core and UI remain loopback-only until a separate authentication/security design exists.
