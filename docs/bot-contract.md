# Noscape bot integration contract (draft v0)

This document defines the first shared conventions for bots that will be managed by Noscape Launcher. It is a draft and will be validated against v-bot and .exe before being treated as stable.

## Container ownership labels

Every managed bot container must include:

| Label | Required | Meaning |
| --- | --- | --- |
| io.noscape.managed | yes | Must be the literal value true |
| io.noscape.bot-id | yes | Stable machine identifier, e.g. v-bot |
| io.noscape.bot-version | recommended | Application version represented by the image |

The Core must not manage containers without the ownership label.

## Runtime expectations

- The bot starts as the container's foreground process; no daemonizing or detached child process.
- The process writes operational logs to stdout/stderr.
- The process exits with a meaningful non-zero status on unrecoverable startup failure.
- Runtime configuration is supplied at deployment time, never baked into the image.
- Persistent state is written only under the declared data directory (initial convention: /data).
- The image runs as a non-root user wherever the bot's dependencies allow it.
- A bot must remain runnable with Docker Compose or docker run without Noscape Launcher.

## Image conventions

- Images are published to GHCR under ghcr.io/vzsca/<repository>.
- Every release receives an immutable version tag (for example 1.0.0).
- The launcher should resolve and pin the image digest when deploying/updating.
- The mutable latest tag may be published for convenience but must not be used as the update source of truth.

## Configuration and secrets

- Each bot owns its own configuration schema and secret set.
- Secrets are injected at runtime and must never be committed, logged, copied into a support bundle, or included in image layers.
- The launcher stores bot data and configuration separately from the replaceable container.
- Updating or recreating a container must preserve declared persistent volumes.

## Lifecycle

The Core owns container lifecycle operations. Bot-specific commands and application configuration remain the responsibility of each bot. The launcher UI must not need to understand Discord.py internals or import bot code.
