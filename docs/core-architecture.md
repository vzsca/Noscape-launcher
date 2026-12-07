# Core architecture

## Scope of the first slice

The first Core slice is deliberately small. It exposes health, discovery and lifecycle operations for containers that already exist and carry the label:

```text
io.noscape.managed=true
```

The Core now reads bot manifests and supports a controlled first installation. It does not yet update or roll back deployments, edit bot configuration after installation, or provide a graphical interface.

## Layers

- **HTTP API:** versioned FastAPI routes and response schemas.
- **Docker adapter:** the only layer that talks to Docker SDK / Engine.
- **Bot contract:** labels and metadata that adapted bots will publish.
- **Future services:** catalog, configuration, install/update, backup and rollback.

## Initial API

| Method | Route | Purpose |
| --- | --- | --- |
| GET | /api/v1/health | Core and Docker health |
| GET | /api/v1/containers | List Noscape-managed containers |
| POST | /api/v1/containers/{id}/start | Start a managed container |
| POST | /api/v1/containers/{id}/stop | Stop a managed container |
| POST | /api/v1/containers/{id}/restart | Restart a managed container |
| GET | /api/v1/containers/{id}/logs?tail=200 | Read recent logs |

## Security boundary

Docker access is effectively host-level administrative access. The API therefore binds to 127.0.0.1 by default. Do not publish this API port, mount the Docker socket into an untrusted container, or expose it on a LAN/WAN without adding authentication, authorization and transport security.

Only containers with the Noscape management label can be operated on. This is an ownership convention, not a security boundary against a hostile host user who already controls Docker.

## Planned next steps

1. Add GHCR release discovery and digest-pinned updates with data-preserving rollback.
2. Add persistent deployment state and safe configuration changes.
3. Adapt v-bot and .exe against the manifest and labels.
4. Build the UI against the stable HTTP API.

## Bot catalogue

The Core reads validated JSON bot manifests from `NOSCAPE_MANIFEST_DIR` (default: `./manifests`). The read-only catalogue API exposes:

- `GET /api/v1/bots`
- `GET /api/v1/bots/{bot_id}`

This stage only discovers and validates bot metadata. It does not install images or create containers.
