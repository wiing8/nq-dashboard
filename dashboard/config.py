"""Config loading: config.yaml + .env (secrets)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
ET = "America/New_York"


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else ROOT / "config.yaml"
    with open(p) as fh:
        cfg = yaml.safe_load(fh) or {}
    _load_env(ROOT / ".env")
    return cfg


def _load_env(path: Path) -> None:
    """Minimal .env reader (python-dotenv if installed)."""
    try:
        from dotenv import load_dotenv
        load_dotenv(path)
        return
    except ImportError:
        pass
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def resolve(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else ROOT / p


def point_value(cfg: dict, instrument: str | None = None) -> float:
    inst = instrument or cfg.get("account", {}).get("instrument") or cfg["instrument"]["symbol"]
    return float(cfg["instrument"]["point_value"][inst])
