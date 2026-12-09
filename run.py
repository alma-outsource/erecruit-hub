"""Entry point: python run.py serve   (or: python run.py run load-contacts file.xlsx --entity crewforce)

Lets the hub run from the project root without installing the package: it puts backend/ on sys.path
and hands the arguments to erecruit_hub.__main__ (no arguments = serve).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from erecruit_hub.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["serve"]))
