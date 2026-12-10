"""Run alembic upgrade/downgrade against PostgreSQL 16 (URL from OPS_DATABASE_URL, never stored).

    OPS_DATABASE_URL = postgresql+psycopg://postgres:<password>@<db-host>:<db-port>/<db>
    python scripts/pg16_migrate.py upgrade | downgrade | current | history
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ACTIONS = {"upgrade": ("upgrade", "head"), "downgrade": ("downgrade", "base"), "current": ("current",), "history": ("history",)}


def main(argv: list[str]) -> int:
    action = argv[1] if len(argv) > 1 else "upgrade"
    if action not in ACTIONS:
        print("usage: pg16_migrate.py upgrade|downgrade|current|history", file=sys.stderr)
        return 2
    if not os.environ.get("OPS_DATABASE_URL"):
        print("OPS_DATABASE_URL is not set", file=sys.stderr)
        return 2
    command = [sys.executable, "-m", "alembic", *ACTIONS[action]]
    env = dict(os.environ, PYTHONUTF8="1")
    return subprocess.run(command, cwd=ROOT, env=env).returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
