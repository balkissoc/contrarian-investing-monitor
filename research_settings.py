"""One place that loads the versioned research settings."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SETTINGS = json.loads((ROOT / "config/research_settings.json").read_text(encoding="utf-8"))
