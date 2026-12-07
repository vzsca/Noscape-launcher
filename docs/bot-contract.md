# Noscape bot integration contract

This document defines the first shared contract for bots managed by Noscape Launcher.

## Runtime requirements

- The bot runs as the container's foreground process.
- Logs are written to stdout/stderr.
- A fatal startup/runtime error exits with a non-zero status.
- Runtime configuration is supplied by the launcher; secrets must not be baked into images.
- Persistent bot data is stored in declared container paths.
- Running as a non-root user is strongly recommended.
- A bot must not require access to the Docker socket or privileged container mode.

## Image and release identity

- Images are published under `ghcr.io/vzsca/<repository>`.
- Every released version gets an immutable semantic-version tag.
- The manifest image reference must match its bot ID and version exactly.
- The launcher will resolve and pin an image digest before deployment; mutable tags such as `latest` are not accepted as manifest versions.

## Manifest format

Each installable bot is described by one JSON manifest in the Core's local manifest directory (default: `./manifests`; override with `NOSCAPE_MANIFEST_DIR`).

A manifest declares:

- `manifest_version`: currently `1`.
- `bot_id`, `name`, `description`, `version` and `image`.
- Optional `release_repository`, restricted to a repository in the `vzsca` GitHub namespace.
- `min_core_version`: the minimum compatible Core version.
- Optional `installable` (default `true`) and `availability_note`. A bot awaiting its first published image can remain visible in the catalogue with `installable: false`; the UI disables installation and the API returns HTTP 409 until the manifest is switched back to `true`. A non-installable manifest must provide an availability note. The launcher never attempts to pull an unpublished image.
- `environment`: names and metadata for runtime settings; secret values are entered separately and never stored in the manifest.
- `volumes`: named Docker volumes and their container mount targets.

The first manifest schema deliberately does not support arbitrary commands, host bind mounts, port publishing, privileged mode, host networking, or Docker socket mounts. Those capabilities would expand the host attack surface and require a separate security design.

## Ownership labels

Every container created by Noscape must carry:

- `io.noscape.managed=true`
- `io.noscape.bot-id=<bot_id>`
- `io.noscape.bot-version=<version>`

The Core only discovers and controls containers carrying the managed label.

## GitHub Releases discovery

When `release_repository` is configured, the Core reads published GitHub Releases from that exact `vzsca/<repository>` allowlisted repository. Drafts and prereleases are excluded by default. Release tags use SemVer and may be prefixed with `v` (for example `v1.2.3`); the corresponding GHCR image tag omits the prefix (`1.2.3`). Invalid/non-SemVer tags are ignored. This endpoint only discovers metadata; it does not install or update a running bot.

## Installation, updates and rollback

The Core can update to a published stable release from the configured `release_repository`. The update endpoint accepts a release version, not an arbitrary image URL. It reuses the existing runtime environment from Docker inspection (never from the SQLite state database), while allowing new required values to be supplied by the caller.

An automatic update is permitted only when the declared named volumes, container targets and access modes match the currently deployed container. The previous container is stopped and retained; the new container uses the same named volumes. If startup or state persistence fails, the Core removes the candidate and attempts to restart the previous container.

Rollback reactivates the most recent retained container. It does not reverse data migrations or restore a filesystem/database snapshot. Bot maintainers must keep persistent data backward-compatible across versions when they want rollback to remain viable. When `healthcheck` is configured, the image must define a Docker `HEALTHCHECK`; the Core waits for Docker to report `healthy` before accepting installation or update. Images without a Docker health check continue to use the `running`-state check only.
