"""Module entrypoint enabling `python -m agy_tg`."""

from __future__ import annotations

from agy_tg.cli import run_cli

if __name__ == "__main__":
    raise SystemExit(run_cli())
