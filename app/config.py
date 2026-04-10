from __future__ import annotations

from pathlib import Path

from app.models import AppConfig


def get_app_support_dir(app_name: str) -> Path:
    return Path.home() / "Library" / "Application Support" / app_name


def build_config() -> AppConfig:
    config = AppConfig()
    config.downloads_dir.mkdir(parents=True, exist_ok=True)
    get_app_support_dir(config.app_name).mkdir(parents=True, exist_ok=True)
    return config
