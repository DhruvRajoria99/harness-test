"""Entry point for the model-overlap-detector skill.

    python .github/skills/model-overlap-detector/scripts/run.py <command> [options]

Run it from the repo root. It is a thin wrapper over ``overlap_detector.cli``: the only thing it adds is a safe
default for ``scan --out``. The reports contain real tenant metadata (model names, owners, DAX), so without an
explicit ``--out`` they go to ``.modeldev/overlap-detector/``, which is git-ignored in this repo, and never to a
tracked folder.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from overlap_detector import cli  # noqa: E402  (needs the path line above)

DEFAULT_OUT = Path(".modeldev") / "overlap-detector"


def with_default_out(argv: list[str]) -> list[str]:
    """Add ``--out .modeldev/overlap-detector`` to a ``scan`` command that gave no ``--out``."""
    if argv and argv[0] == "scan" and not any(a == "--out" or a.startswith("--out=") for a in argv):
        return [*argv, "--out", str(DEFAULT_OUT)]
    return argv


def main(argv: list[str] | None = None) -> int:
    """Run the CLI."""
    return cli.main(with_default_out(list(sys.argv[1:] if argv is None else argv)))


if __name__ == "__main__":
    raise SystemExit(main())
