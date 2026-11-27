"""t-simulation core v2 prototype (research). Imports pure MVP functions from src/."""

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[4] / "services" / "simulation" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
