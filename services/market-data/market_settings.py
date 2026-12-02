"""Market Data reads host defaults from the repository root, not service-local files."""

import os
from pathlib import Path

from dotenv import dotenv_values


def market_settings():
    root = next((p for p in Path(__file__).resolve().parents if (p / "compose.yaml").is_file()), None)
    defaults = dotenv_values(root / ".env") if root else {}
    return {**defaults, **os.environ}
