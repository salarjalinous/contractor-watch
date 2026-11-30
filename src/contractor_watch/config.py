"""Load project settings from config.toml."""

import tomllib
from pathlib import Path


def load_config(path: str | Path = "config.toml") -> dict:
    """Read the TOML config file and return it as a dict."""
    with open(path, "rb") as f:
        return tomllib.load(f)
