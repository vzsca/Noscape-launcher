# Noscape Rust Core

Incremental Rust implementation of the Noscape Launcher backend.

## Scope

Rust is introduced for the versioned HTTP API, Docker Engine integration, manifest validation, deployment persistence, and asynchronous deployment orchestration. The browser UI remains HTML/CSS/JavaScript. The small static-file server and development/packaging helpers remain Python because rewriting them would add complexity without a meaningful product benefit.

## Current migration status

The Rust service now implements this first compatible API slice:

- `GET /api/v1/health`
- `GET /api/v1/bots`
- `GET /api/v1/bots/{bot_id}`
- `GET /api/v1/containers`
- `POST /api/v1/containers/{container_id}/start`
- `POST /api/v1/containers/{container_id}/stop`
- `POST /api/v1/containers/{container_id}/restart`
- `GET /api/v1/containers/{container_id}/logs?tail=200`

The catalogue reader validates each JSON manifest and refuses malformed entries, duplicate bot IDs, and symlink entries. Docker operations only target containers carrying `io.noscape.managed=true`. Log tail is bounded to 1–1000 lines. The service remains loopback-only.

The Python Core is still the active backend used by the UI. The UI proxy has deliberately not been switched. Install/configuration, release discovery, update, rollback, deployment/history endpoints, and persistent deployment writes are not yet ported to Rust.

## Run locally

Requires Rust 1.85+ and a reachable local Docker Engine.

    cd rust-core
    cargo run

The service listens on 127.0.0.1:8765 by default. Configuration:

- `NOSCAPE_HOST` — loopback address only; defaults to `127.0.0.1`
- `NOSCAPE_PORT` — defaults to `8765`
- `NOSCAPE_STATE_DB` — defaults to `./data/noscape.db`
- `NOSCAPE_MANIFEST_DIR` — defaults to `./manifests`, relative to the process working directory

Run from the repository root if using the default manifest directory:

    cargo run --manifest-path rust-core/Cargo.toml

## Migration rule

Do not point the UI proxy at this service until every currently supported `/api/v1` endpoint has parity and the contract tests pass against both implementations. Keep the existing Python Core available during the transition. Do not run two Core instances against the same deployment database while schema ownership is being migrated.
