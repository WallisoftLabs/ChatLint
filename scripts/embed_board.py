#!/usr/bin/env python3
"""Keep the scoreboard inside the README in sync with SCOREBOARD.md.

The README is the page GitHub renders and Google indexes, so the board belongs
in it rather than behind a link. It is generated, which means it can drift, so
CI runs this with --check and fails if the committed README no longer matches.

    python scripts/embed_board.py            # rewrite the README in place
    python scripts/embed_board.py --check    # exit 1 if it is out of date
"""

from __future__ import annotations

import argparse
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
BOARD = ROOT / "SCOREBOARD.md"

BEGIN = "<!-- BEGIN SCOREBOARD -->"
END = "<!-- END SCOREBOARD -->"


def board_body() -> str:
    """SCOREBOARD.md without its own H1, so it nests under the README's heading."""
    lines = BOARD.read_text(encoding="utf-8").splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    return "\n".join(lines).strip()


def rendered() -> str:
    text = README.read_text(encoding="utf-8")
    if BEGIN not in text or END not in text:
        sys.exit(f"README is missing the {BEGIN} / {END} markers")
    head, rest = text.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    return f"{head}{BEGIN}\n\n{board_body()}\n\n{END}{tail}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="exit 1 if the README is stale")
    args = ap.parse_args()

    want = rendered()
    if args.check:
        if README.read_text(encoding="utf-8") != want:
            print("README scoreboard is stale. Run: python scripts/embed_board.py", file=sys.stderr)
            return 1
        print("README scoreboard is up to date")
        return 0

    README.write_text(want, encoding="utf-8")
    print(f"embedded {BOARD.name} into {README.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
