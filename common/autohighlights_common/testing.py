"""Helpers for the jobs' tests, which run from the repo with this package installed from it (`pip install -e`)."""

import tomllib
from pathlib import Path
from typing import TypeVar

from autohighlights_common.settings import JobSettings

EXAMPLE_FILE = Path(__file__).resolve().parents[2] / "settings.example.toml"

Settings = TypeVar("Settings", bound=JobSettings)


def example_settings(model: type[Settings]) -> Settings:
    """A job's settings as the orchestrator passes them, with the defaults of settings.example.toml."""
    raw = tomllib.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))
    return model.model_validate({name: raw[name] for name in model.model_fields})
