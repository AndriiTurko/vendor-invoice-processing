"""Run the local Django reviewer or regenerate the unattended fixture results."""

import argparse
import os
from pathlib import Path

import django
from django.core.management import CommandError, call_command
from django.db import DatabaseError

from .outcomes import OUTCOMES_PATH, write


def _run(args):
    if args.db is not None:
        os.environ["RECEIVING_DB"] = str(args.db)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "receiving.settings")
    django.setup()

    from .seed import seed

    call_command("migrate", interactive=False, verbosity=0)
    seed()
    if args.host == "0.0.0.0" and args.port:
        print(f"Open Vendor Invoice Receiving at http://127.0.0.1:{args.port}/", flush=True)
    call_command("runserver", f"{args.host}:{args.port}", use_reloader=False)


def main():
    parser = argparse.ArgumentParser(description="Vendor Invoice Receiving")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="migrate, seed and serve the local staff screen")
    run.add_argument("--db", type=Path, help="SQLite file for durable state (default: receiving.sqlite3)")
    run.add_argument(
        "--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1",
        help="listen address (the container listens on 0.0.0.0)",
    )
    run.add_argument("--port", type=int, default=8000, help="local HTTP port (default: 8000)")
    outcomes = commands.add_parser("outcomes", help="regenerate the unattended fixture results")
    outcomes.add_argument("--output", type=Path, default=OUTCOMES_PATH, help="destination JSON file")
    args = parser.parse_args()

    try:
        if args.command == "run":
            _run(args)
        else:
            print(f"Wrote {write(args.output)}")
    except (CommandError, DatabaseError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
