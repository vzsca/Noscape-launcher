"""CLI entry point for the Noscape Core API."""

from __future__ import annotations

import argparse
import json
import sys

import uvicorn

from noscape_core.api import create_app
from noscape_core.config import Settings
from noscape_core.state_store import DeploymentStore


def run_storage() -> None:
    parser = argparse.ArgumentParser(prog="noscape-storage")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List verified SQLite backups")
    restore = commands.add_parser(
        "restore", help="Restore a verified backup while Noscape Core is stopped"
    )
    restore.add_argument("backup_name", help="Exact backup filename from the list command")
    args = parser.parse_args()
    settings = Settings.from_env()
    try:
        if args.command == "list":
            print(json.dumps(DeploymentStore.list_backups(settings.state_db), indent=2))
        else:
            result = DeploymentStore.restore_backup(settings.state_db, args.backup_name)
            print(json.dumps(result, indent=2))
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"noscape-storage: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


def run() -> None:
    settings = Settings.from_env()
    uvicorn.run(
        create_app(),
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
    )


app = create_app()

if __name__ == "__main__":
    run()
