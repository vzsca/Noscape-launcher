# Controlled bot installation

The first deployment implementation installs one manifest-approved bot at a time.

## API

`POST /api/v1/bots/{bot_id}/install`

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

Update and rollback are not implemented yet. GitHub Release discovery is available separately when a manifest configures an allowlisted `release_repository`.

## API behavior

The Core exposes the installation workflow at `POST /api/v1/bots/{bot_id}/install`. It returns HTTP 201 with the container ID, deployed version and resolved image digest. A missing bot returns 404, an already-installed bot returns 409, invalid environment input returns 422, and Docker deployment failures return 502 or 503 depending on whether the Engine is reachable.

The endpoint accepts only the `environment` object defined by `BotInstallRequest`. Secret values are passed to Docker at container creation and are not copied into the response or manifest catalogue.

Before reusing an existing named volume, the installer verifies its Noscape ownership labels and refuses unowned volumes.
