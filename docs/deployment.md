# Controlled bot installation

The first deployment implementation installs one manifest-approved bot at a time.

## API

`POST /api/v1/bots/{bot_id}/install`

`POST /api/v1/bots/{bot_id}/configuration`

Request body:

```json
{
  "environment": {
    "DISCORD_TOKEN": "provided-at-install-time"
  }
}
```

Only environment variables declared by the manifest are accepted. Required values must be supplied, optional defaults are applied, and undeclared keys are rejected. The API response never includes environment values.

## Docker deployment policy

- Pull only the exact GHCR image reference declared in the local manifest.
- Inspect the pulled image and require a repository digest.
- Create the container from the resolved local image ID, not the mutable tag.
- Create named Docker volumes only; no host bind mounts.
- Apply Noscape ownership, bot-version and image-digest labels.
- Drop all Linux capabilities, enable `no-new-privileges`, set a PID limit, and use Docker's init process.
- Do not publish ports, enable host networking, mount the Docker socket, or run privileged.
- Refuse a second install for the same bot ID.
- If the container fails to start, remove that container. Created named volumes are retained for diagnosis/retry.

The Core persists current deployment metadata and an append-only deployment history in SQLite (default `./data/noscape.db`, configurable with `NOSCAPE_STATE_DB`). The database contains bot/container identifiers, version, image digest, named volume references and status. Runtime environment values, including secrets, are deliberately excluded. If the state write fails after a container starts, the new container is removed rather than leaving an untracked deployment.

## Configuration changes

The local UI can replace selected runtime environment values after installation through
`POST /api/v1/bots/{bot_id}/configuration`. The request uses the same `environment`
object as installation. At least one value must be supplied; omitted values are retained
from the current container, including secrets. The API never returns these values.

A configuration-only change recreates the container using the exact image ID and digest
already deployed; it does not pull a potentially changed tag. The existing named volumes
are reused, and the previous container is retained for rollback. The configuration change
is recorded in deployment history as an update. Docker administrators can still inspect
runtime environment values through the Docker Engine API.

## Update and rollback

- `POST /api/v1/bots/{bot_id}/update` accepts a published stable release version and optional environment overrides.
- The Core verifies the requested version exists in the configured GitHub Releases repository, pulls its GHCR image, and pins the resulting image ID/digest.
- Runtime environment is read from the existing container's Docker configuration. Values declared by the new manifest are retained; removed variables are dropped and newly required values must be supplied in the update request. Secrets are not copied into SQLite, but Docker administrators can still inspect container environment through the Docker Engine.
- Updates are allowed only when the named volume set, targets and read/write modes remain identical. A volume layout change is refused rather than silently moving or replacing data.
- The old container is stopped and retained. The candidate starts with the same named volumes. If it fails to start or state cannot be persisted, the candidate is removed and the previous container is restarted.
- `POST /api/v1/bots/{bot_id}/rollback` reactivates the most recent retained deployment and stops the current one. The displaced container is retained, allowing another rollback.
- By default, the Core checks Docker's `running` state. A manifest may opt into Docker `HEALTHCHECK` gating with `healthcheck.startup_timeout_seconds` and `healthcheck.poll_interval_seconds`; an image without a health check is rejected when this policy is enabled.

Rollback restores the previous container and image, **not a backup of the bot's data**. Bots must use backward-compatible/expand-contract database migrations if rollback is expected. An irreversible data migration may make an older image incompatible with the current volume contents.

## API behavior

The Core exposes the installation workflow at `POST /api/v1/bots/{bot_id}/install`. It returns HTTP 201 with the container ID, deployed version and resolved image digest. A missing bot returns 404, an already-installed bot returns 409, invalid environment input returns 422, and Docker deployment failures return 502 or 503 depending on whether the Engine is reachable.

The endpoint accepts only the `environment` object defined by `BotInstallRequest`. Secret values are passed to Docker at container creation and are not copied into the response or manifest catalogue.

Before reusing an existing named volume, the installer verifies its Noscape ownership labels and refuses unowned volumes.


## Deployment state and history API

- `GET /api/v1/bots/{bot_id}/deployment` returns the current deployment metadata.
- `GET /api/v1/bots/{bot_id}/history?limit=20` returns the newest history entries (1–100).

These responses contain image digests, versions, container identifiers, volume names, statuses and timestamps. They never include container environment variables or secrets.

## Concurrent operations

Install, update and rollback operations are serialized per bot inside the Core process. A conflicting operation receives HTTP 409 instead of racing another deployment. This is a process-local lock: run a single Uvicorn worker. It is not a distributed lock and does not protect multiple Core processes sharing the same Docker daemon or SQLite database.


## Docker health checks

A bot manifest may opt into health gating:

```json
{
  "healthcheck": {
    "startup_timeout_seconds": 90,
    "poll_interval_seconds": 2
  }
}
```

When configured, the image must contain a Dockerfile `HEALTHCHECK`. The Core waits for Docker's health status to become `healthy` after the container starts. An `unhealthy` result, missing health check, unexpected status, or startup timeout fails the deployment. During an update, the candidate is removed and the previous container is restarted on failure.

This is only as meaningful as the check implemented by the bot image. Bot maintainers should make the check verify actual application readiness (for example, successful initialization and a working Discord connection), not merely that the Python process exists. Rollback currently restores the retained container and verifies it is running; it does not re-run the manifest's health policy.



## SQLite backup history and offline restore

The Core creates a verified SQLite snapshot before applying its schema initialization on startup.
The latest snapshot is stored beside the database as \<database\>.backup; up to 10 timestamped
snapshots are retained in \<database\>.backups/. Each snapshot is checked with SQLite
integrity_check and checked for a supported schema version before it is listed as valid.
Runtime secrets and bot volume contents are not part of these snapshots.

List available backups with the Python installation:

\`\`\`bash
noscape-storage list
\`\`\`

Or with the Rust Core binary:

\`\`\`bash
noscape-core storage list
\`\`\`

### Restore procedure

**Stop every Noscape Core process first.** Do not run restore while Python Core, Rust Core,
or another process is using the same SQLite database. Bot containers may remain running;
restoring SQLite does not restore or roll back their Docker volumes.

1. Set NOSCAPE_STATE_DB to the exact database path used by the Core.
2. Run the list command and choose the exact filename of a verified backup.
3. Restore that filename using the matching Core implementation:

\`\`\`bash
noscape-storage restore 20261209T120000123456Z.sqlite3
\`\`\`

Or:

\`\`\`bash
noscape-core storage restore 20261209T120000123456Z.sqlite3
\`\`\`

The restore command validates the source and a staged copy, preserves the current database as
\<database\>.pre-restore (and preserves WAL/SHM sidecars where present), removes stale WAL
sidecars before replacement, and then replaces the active database. It rejects path traversal,
unknown filenames, corrupt backups, incomplete schemas and unsupported future schema versions.
It never chooses a backup automatically.

4. Restart the Core and inspect /api/v1/health, each bot's deployment endpoint and history.
5. If startup reconciliation reports that a referenced Docker container is missing or does
   not match the restored metadata, stop and investigate manually. Do not delete bot volumes
   or assume that restoring SQLite also restored the bot's application data.

The restore is an offline metadata recovery operation, not a Docker rollback and not a
volume-level backup. Keep independent backups of bot data volumes if those need recovery too.
