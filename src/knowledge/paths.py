"""Resolve the read-only Xiaohongshu snapshot location."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
DEFAULT_XHS_DIR = "data/xhs_travel_dataset"


def _configured_path() -> str:
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return DEFAULT_XHS_DIR
    knowledge = data.get("knowledge") if isinstance(data, dict) else None
    configured = knowledge.get("xhs_dir") if isinstance(knowledge, dict) else None
    return str(configured).strip() if configured else DEFAULT_XHS_DIR


def xhs_dir() -> Path:
    """Return the snapshot directory, anchoring relative paths at the repo root."""
    load_dotenv(REPO_ROOT / ".env")
    raw = os.getenv("TRIPFLOW_XHS_DIR")
    value = raw.strip() if raw and raw.strip() else _configured_path()
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path.resolve()


def xhs_available() -> bool:
    """A snapshot is available only when its canonical CSV exists."""
    return (xhs_dir() / "posts.csv").is_file()
