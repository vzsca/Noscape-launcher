# Noscape Launcher UI

The browser interface is a separate local process. It serves static files from
`src/noscape_ui/static/` and forwards the versioned API requests to the Core
through a narrow same-origin proxy. The UI does not import the Core's Docker
runtime or own deployment logic.

## Start locally

Install the project and development dependencies:

```bash
python -m pip install -e ".[dev]"
```

Start the Core from the repository root so it can load the checked-in
`manifests/` directory:

```bash
noscape-core
```

In a second terminal:

```bash
noscape-ui
```

Open [http://127.0.0.1:4173](http://127.0.0.1:4173).

The Core defaults to `http://127.0.0.1:8765`. The UI proxy uses
`NOSCAPE_CORE_URL` when configured; it must be an HTTP loopback origin.
The UI server also binds to loopback only.

## Frontend structure

The frontend uses vanilla JavaScript ES modules and CSS. It has no build step
or runtime JavaScript dependencies.

```text
src/noscape_ui/
  server.py
  static/
    index.html
    assets/
      css/       shared shell + page stylesheets
      js/        API client, state, router, dialogs and sidebar
      js/pages/  dashboard, catalogue, containers, health, settings, login, bot
      pages/     one HTML fragment per route
```

Each page has an HTML fragment, a stylesheet and a module exporting
`mount(root, params)`; modules may also export `update` and `unmount`.
The server returns the app shell for known browser routes so deep links and
refreshes work, while unknown paths remain 404s.

## Routes and workflows

| URL | Page |
| --- | --- |
| `/` | Redirects in the browser to the configured start page (default `/dashboard`) |
| `/dashboard` | Core/Docker counters, installed bots and recent deployment activity |
| `/catalogue` | Manifest catalogue and bot installation |
| `/containers` | Noscape-managed containers and start/stop/restart actions |
| `/health` | Core, Docker, bot and container status (`/status` is an alias) |
| `/settings` | Browser preferences: operator label, start page and refresh interval |
| `/login` | Sets the cosmetic operator label for this browser |
| `/bots/<id>` | Per-bot overview, releases, update/rollback, history and logs |

The bot status control in the sidebar switches between installed bots and
offers start, stop and restart actions. A manifest marked
`installable: false` remains visible in the catalogue with its availability
note, but installation is disabled until the manifest is made installable.

## API compatibility

The UI uses the existing Python Core contract:

- `GET /api/v1/health`, `/api/v1/bots`, `/api/v1/bots/{id}`,
  `/api/v1/bots/{id}/deployment`, `/api/v1/bots/{id}/history`,
  `/api/v1/bots/{id}/releases`, and `/api/v1/containers`.
- `POST /api/v1/bots/{id}/install` with `{ "environment": {} }`.
- `POST /api/v1/bots/{id}/update` with `{ "version": "...", "environment": {} }`.
- `POST /api/v1/bots/{id}/rollback`.
- Container `start`, `stop`, `restart`, and `logs` routes.

The Core remains independent of the UI and can still be used directly.

## Security and limitations

The UI has no user authentication. The operator name is a local browser
preference, not an account or access-control boundary. The proxy accepts only
versioned API paths, limits request bodies to 1 MiB, forwards only to a
loopback Core origin, validates local Host and same-origin POST requests, and
sets restrictive browser security headers.

These proxy checks protect requests routed through the UI server. The Core API
itself remains unauthenticated and must not be exposed to untrusted browser
origins. Keep both processes on loopback. Do not expose the Core API, UI server
or Docker socket to a LAN/WAN. A future remote-access mode requires Core-level
Host/Origin protection and authentication, not just the UI proxy checks.
