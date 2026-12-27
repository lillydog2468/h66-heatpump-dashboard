"""Configuration from a JSON file, with environment overrides."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from poller.fetch import ReadOnlyError, home_url
from poller.boost import BoostConfig, parse_config as parse_boost
from poller.hubitat import HubitatConfig, parse_config as parse_hubitat
from poller.grid import GridConfig, parse_config as parse_grid
from poller.sewage import SewageConfig, parse_config as parse_sewage
from poller.electricity import ElectricityConfig, parse_config as parse_electricity

DEFAULT_POLL_SECONDS = 90
DEFAULT_EXPORT_SECONDS = 600


@dataclass
class Config:
    h66_url: str
    poll_interval_seconds: int = DEFAULT_POLL_SECONDS
    export_interval_seconds: int = DEFAULT_EXPORT_SECONDS
    timeout_seconds: float = 20
    repo_path: Path = Path(".")
    db_path: Path = Path("data/h66.db")
    commissioned_year: int = 2004
    timezone: str = "Europe/London"
    git_remote: str = "origin"
    git_branch: str = "main"
    git_push: bool = True
    preceding_samples: int = 5
    # Local live dashboard. A port of 0 leaves the server off.
    local_server_port: int = 0
    local_server_bind: str = "127.0.0.1"
    # Full-resolution samples are kept this long, then thinned to one per 90 s.
    raw_keep_hours: int = 36
    hubitat: HubitatConfig = field(default_factory=HubitatConfig)
    boost: BoostConfig = field(default_factory=BoostConfig)
    grid: GridConfig = field(default_factory=GridConfig)
    sewage: SewageConfig = field(default_factory=SewageConfig)
    electricity: ElectricityConfig = field(default_factory=ElectricityConfig)


def _env_int(name: str) -> int | None:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return None
    return int(raw)


def _env_bool(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return None
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def load_config(path: str | None = None) -> Config:
    explicit = path or os.environ.get("H66_CONFIG")
    data: dict = {}
    config_path: Path | None = None
    if explicit:
        config_path = Path(explicit).expanduser()
        data = json.loads(config_path.read_text(encoding="utf-8"))
    elif Path("config.json").is_file():
        config_path = Path("config.json")
        data = json.loads(config_path.read_text(encoding="utf-8"))

    if config_path is not None:
        base = config_path.resolve().parent
    else:
        base = Path.cwd()

    repo_value = os.environ.get("H66_REPO") or data.get("repo_path") or str(base)
    repo = Path(repo_value).expanduser()
    if not repo.is_absolute():
        repo = (base / repo).resolve()
    else:
        repo = repo.resolve()

    db_value = os.environ.get("H66_DB") or data.get("db_path") or "data/h66.db"
    db = Path(db_value).expanduser()
    if not db.is_absolute():
        db = repo / db

    url = os.environ.get("H66_URL") or data.get("h66_url")
    if not url:
        raise ReadOnlyError(
            "Set h66_url in config.json (see config.example.json) or in H66_URL."
        )
    # Validates the scheme and host, and drops any path or query.
    url = home_url(str(url))

    poll = _env_int("H66_POLL_INTERVAL")
    if poll is None:
        poll = int(data.get("poll_interval_seconds", DEFAULT_POLL_SECONDS))
    export = _env_int("H66_EXPORT_INTERVAL")
    if export is None:
        export = int(data.get("export_interval_seconds", DEFAULT_EXPORT_SECONDS))
    if poll < 10:
        poll = 10
    if export < 60:
        export = 60

    year = _env_int("H66_COMMISSIONED_YEAR")
    if year is None:
        year = int(data.get("commissioned_year", 2004))
    if year < 1980 or year > 2100:
        raise ReadOnlyError("commissioned_year looks wrong")

    timezone_name = str(data.get("timezone") or "Europe/London")
    ZoneInfo(timezone_name)

    preceding = int(data.get("preceding_samples", 5))
    preceding = min(20, max(1, preceding))

    push = _env_bool("H66_GIT_PUSH")
    if push is None:
        push = bool(data.get("git_push", True))

    timeout = float(data.get("timeout_seconds", 20))

    port = _env_int("H66_LOCAL_PORT")
    if port is None:
        port = int(data.get("local_server_port", 0) or 0)
    if port < 0 or port > 65535:
        raise ReadOnlyError("local_server_port looks wrong")
    bind = str(data.get("local_server_bind") or "127.0.0.1")
    raw_keep = max(6, int(data.get("raw_keep_hours", 36)))
    hubitat = parse_hubitat(data.get("hubitat_push"))
    boost = parse_boost(data.get("hot_water_boost"))
    grid = parse_grid(data.get("grid_power"))
    sewage = parse_sewage(
        data.get("sewage"),
        maker_base_url=str((data.get("hubitat_push") or {}).get("base_url") or ""),
        timezone_name=timezone_name,
    )
    electricity = parse_electricity(data.get("electricity"))

    return Config(
        h66_url=url,
        poll_interval_seconds=poll,
        export_interval_seconds=export,
        timeout_seconds=timeout,
        repo_path=repo,
        db_path=db,
        commissioned_year=year,
        timezone=timezone_name,
        git_remote=str(data.get("git_remote") or "origin"),
        git_branch=str(data.get("git_branch") or "main"),
        git_push=push,
        preceding_samples=preceding,
        local_server_port=port,
        local_server_bind=bind,
        raw_keep_hours=raw_keep,
        hubitat=hubitat,
        boost=boost,
        grid=grid,
        sewage=sewage,
        electricity=electricity,
    )
