"""Sandbox entrypoint: hand make.fun the PREDICTED.json bind receipt.

The live bot lives in python/bot.py and runs on the entrant's own machine;
the grader sandbox is offline and only reads /output/PREDICTED.json.
"""

import shutil
import sys
from pathlib import Path


def main() -> int:
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/output")
    here = Path(__file__).resolve().parent
    source = here / "PREDICTED.json"
    if not source.exists():
        source = Path("/bot/PREDICTED.json")
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, out_dir / "PREDICTED.json")
    print(f"copied {source} -> {out_dir / 'PREDICTED.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
