"""Render views of the saved Gen1 multishell experiment."""
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from examples.s4_handover.view import main


if __name__ == "__main__":
    main(Path(__file__).parent / "output")
