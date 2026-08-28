"""Configuration and registry loading."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .models import Company

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "config.yaml"
DEFAULT_COMPANIES = PROJECT_ROOT / "data" / "companies.yaml"
DEFAULT_CITIES = PROJECT_ROOT / "data" / "cities.yaml"
DEFAULT_MANUAL = PROJECT_ROOT / "data" / "manual_postings.json"
DEFAULT_DB = PROJECT_ROOT / "state" / "postings.sqlite3"
DEFAULT_OVERRIDES = PROJECT_ROOT / "data" / "ats_overrides.yaml"


def _read_yaml(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


@dataclass
class Settings:
    config: dict[str, Any]
    companies: list[Company]
    gazetteer: dict[str, Any]
    project_root: Path = PROJECT_ROOT
    manual_path: Path = DEFAULT_MANUAL
    db_path: Path = DEFAULT_DB
    overrides_path: Path = DEFAULT_OVERRIDES

    @property
    def output_dir(self) -> Path:
        directory = self.config["output"].get("directory", "reports")
        path = Path(directory)
        return path if path.is_absolute() else self.project_root / path

    def company(self, slug: str) -> Company | None:
        return next((c for c in self.companies if c.slug == slug), None)


def load_settings(
    config_path: str | Path = DEFAULT_CONFIG,
    companies_path: str | Path = DEFAULT_COMPANIES,
    cities_path: str | Path = DEFAULT_CITIES,
    overrides_path: str | Path = DEFAULT_OVERRIDES,
) -> Settings:
    config = _read_yaml(Path(config_path))
    registry = _read_yaml(Path(companies_path))
    companies = [Company.from_dict(row) for row in registry.get("companies", [])]
    gazetteer = _read_yaml(Path(cities_path))

    # Endpoints written by `discover --write` win over the hand-maintained file.
    from .discover import load_overrides

    for slug, ats in load_overrides(overrides_path).items():
        company = next((c for c in companies if c.slug == slug), None)
        if company and ats:
            company.ats = dict(ats)

    return Settings(
        config=config,
        companies=companies,
        gazetteer=gazetteer,
        overrides_path=Path(overrides_path),
    )
