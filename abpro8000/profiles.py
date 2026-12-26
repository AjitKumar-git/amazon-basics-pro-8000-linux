"""Local JSON profile storage in ~/.config/abpro8000/profiles/."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .protocol import ButtonMap, DpiSettings, LightingSettings, PollingRate

PROFILE_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "abpro8000" / "profiles"


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip()).strip("-")
    if not cleaned:
        raise ValueError(f"Invalid profile name: {name!r}")
    return cleaned


def list_profiles() -> list[str]:
    if not PROFILE_DIR.exists():
        return []
    return sorted(p.stem for p in PROFILE_DIR.glob("*.json"))


def save_profile(
    name: str,
    dpi: DpiSettings,
    lighting: LightingSettings,
    polling: PollingRate,
    buttons: ButtonMap | None = None,
) -> Path:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    path = PROFILE_DIR / f"{_safe_name(name)}.json"
    data = {
        "name": name,
        "dpi": dpi.as_dict(),
        "lighting": lighting.as_dict(),
        "polling_hz": polling.hz,
    }
    if buttons is not None:
        data["buttons"] = buttons.as_dict()
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def load_profile(name: str) -> dict:
    path = PROFILE_DIR / f"{_safe_name(name)}.json"
    if not path.exists():
        raise FileNotFoundError(f"Profile not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))
