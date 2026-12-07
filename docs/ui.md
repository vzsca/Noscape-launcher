# Noscape Launcher UI

The graphical launcher is a separate, local browser interface. It talks to the Core through a narrow same-origin proxy and does not import or control Docker directly.

## Start locally

Install the project and dependencies:

```bash
python -m pip install -e ".[dev]"
```

In one terminal, start the Core from the repository root so it can load the checked-in `manifests/` directory:

```bash
noscape-core
```

In a second terminal:

```bash
noscape-ui
```

Open [http://127.0.0.1:4173](http://127.0.0.1:4173).

The UI server binds to loopback only. Its `/api/v1/*` proxy forwards requests only to the loopback Core origin configured by `NOSCAPE_CORE_URL` (default `http://127.0.0.1:8765`). The Core API remains independently usable and does not serve or depend on the UI. The UI proxy accepts only GET and POST API requests and limits request bodies to 1 MiB.

Optional settings:

- `NOSCAPE_UI_PORT`: UI port, default `4173`.
- `NOSCAPE_CORE_URL`: loopback Core origin, default `http://127.0.0.1:8765`.

Both services are intentionally local-only. Do not bind them to a LAN/WAN interface or expose Docker control to an untrusted network. The Core's Docker socket access is equivalent to host-level administrative access.

## Current UI workflows

- Core and Docker availability indicator.
- Local bot manifest catalogue.
- Install form generated from each manifest's environment schema.
- Managed container list and start, stop, restart and log actions.
- Current deployment metadata, stable release discovery with publication dates, release notes and GitHub links, update and rollback.
- Deployment history.

Secret fields use password inputs during installation and configuration changes. Values are sent to the local Core only when submitted; the UI does not write secrets to browser storage. The Core never returns environment values in deployment metadata.

## Current limitations

- The interface is browser-based, not a native Windows desktop application.
- The initial manifest versions describe the adapter branches; matching GHCR images must be published before installation can succeed.
- Installed bots can be reconfigured from the details page. Only entered values are replaced; blank fields keep their current values. The Core recreates the container with the same image and persistent volumes, while retaining the previous container for rollback. Secret values remain in Docker runtime configuration and are never returned by the API or stored in SQLite.
- Activity is deployment history, not a general audit log or a live Docker event stream.
- Multi-user access, remote administration and network exposure are intentionally unsupported.
