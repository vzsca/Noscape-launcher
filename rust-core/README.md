# Noscape Rust Core

Incremental Rust implementation of the Noscape Launcher backend.

## Scope

Rust is introduced for the versioned HTTP API, Docker Engine integration, manifest validation, deployment persistence, and asynchronous deployment orchestration. The browser UI remains HTML/CSS/JavaScript. The small static-file server and development/packaging helpers remain Python because rewriting them would add complexity without a meaningful product benefit.

## Current migration status

This branch adds the Rust service foundation only:
- loopback-only bind configuration
- GET /api/v1/health
- Docker Engine connectivity reporting
- manifest data types and validation primitives
- SQLite schema initialization

It does not yet replace the Python Core's bot catalogue, install, configuration, update, rollback, container actions, logs, or release discovery endpoints. Python remains the operational backend until API parity and integration tests are complete.

## Run locally

Requires Rust 1.85+ and a reachable local Docker Engine.

    cd rust-core
    cargo run

The service listens on 127.0.0.1:8765 by default. Configuration uses NOSCAPE_HOST, NOSCAPE_PORT, and NOSCAPE_STATE_DB.

## Migration rule

Do not point the UI proxy at this service until every currently supported /api/v1 endpoint has parity and the contract tests pass against both implementations. Keep the existing Python Core available during the transition. Do not run two Core instances against the same deployment database while schema ownership is being migrated.
