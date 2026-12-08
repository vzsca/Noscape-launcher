# Noscape Rust Core

Incremental Rust implementation of the Noscape Launcher backend.

## Scope

Rust owns the local control API, Docker Engine adapter, manifest validation, deployment persistence, GitHub Releases discovery, and install/update/rollback orchestration. The browser UI remains HTML/CSS/JavaScript. The small static-file server and development/packaging helpers remain Python because rewriting them would add maintenance cost without a meaningful product benefit.

## Current migration status

Implemented API routes:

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

The manifest reader validates JSON manifests, ignores symlinks/non-JSON files, rejects malformed entries and duplicate bot IDs, and returns deterministic ordering. Docker operations only target containers carrying `io.noscape.managed=true`; each action and log read re-inspects ownership. Log tail is bounded to 1–1000 lines.

The first Rust install flow validates manifest-defined environment variables, pulls the approved GHCR image, verifies its repository digest, pins container creation to the immutable image ID, creates and verifies bot-owned named volumes, applies capability dropping, `no-new-privileges`, init and PID-limit settings, and waits for a required Docker HEALTHCHECK before recording the deployment. Per-bot operations use non-blocking locks. Failed candidate containers are removed; if SQLite persistence fails after startup, ownership-checked cleanup is attempted.

The SQLite adapter preserves the existing `deployments` and `deployment_history` tables. It supports atomic current-state/history writes and reads for current deployment, previous deployment, and bounded history. The GitHub Releases client only accepts repositories in the `vzsca` namespace, uses an 8-second timeout, excludes drafts and excludes prereleases by default, validates versions with SemVer, sorts releases descending, and marks the active version.

The Rust service remains loopback-only. The Python Core is still the active backend used by the UI; the UI proxy has deliberately not been switched. Installation, configuration updates, version updates and rollback are implemented. The update route validates the requested stable GitHub Release version; configuration updates preserve the existing deployment version while applying declared settings. Unit tests cover requested-version selection, prerelease rejection, strict install/update request validation, install response shape and missing-catalogue behavior. Mock Docker API fault-injection tests verify that candidate-removal failure does not skip restoration of the previous container, restoration failure is surfaced as `RecoveryFailed`, missing containers map to 404, and daemon failures map to an unavailable state. Docker connection/list/inspection failures map to HTTP 503; missing containers map to 404; action and log failures map to HTTP 502. A focused API test protects the 503-versus-502 contract. The dedicated Rust Docker E2E workflow uses two disposable local image tags and a loopback Releases fixture to exercise install, lifecycle actions, update, rollback, SQLite write-failure recovery and persistence across Core restart. A separate smoke test launches the real Python UI proxy against the Rust Core, and a 19-case integration matrix compares Python and Rust HTTP status/validation behavior plus deterministic response payloads.

## Run locally

Requires Rust 1.85+ and a reachable local Docker Engine.

    cargo run --manifest-path rust-core/Cargo.toml

The service listens on 127.0.0.1:8765 by default. Configuration:

- `NOSCAPE_HOST` — loopback address only; defaults to `127.0.0.1`
- `NOSCAPE_PORT` — defaults to `8765`
- `NOSCAPE_STATE_DB` — defaults to `./data/noscape.db`
- `NOSCAPE_MANIFEST_DIR` — defaults to `./manifests`, relative to the process working directory
- `NOSCAPE_GITHUB_API_BASE` — optional Releases API base URL override for local testing; production requests are restricted to `https://api.github.com`, while HTTP is accepted only for loopback test servers (`localhost`, `127.0.0.1` or `::1`)

## Migration rule

Do not point the UI proxy at this service until every currently supported `/api/v1` endpoint has parity and contract tests pass against both implementations. Keep the existing Python Core available during the transition. Do not run two Core instances against the same deployment database while schema ownership is being migrated.
