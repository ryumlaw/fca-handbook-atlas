"""Paths and settings. All paths are absolute, derived from the project root."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
# Folder that holds data/ and logs/. Default: the project folder.
STORAGE_DIR = Path(os.getenv("FCA_STORAGE_DIR", "").strip() or ROOT)


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def raw(self) -> Path:
        return self.root / "data" / "raw"

    @property
    def tree_file(self) -> Path:
        return self.raw / "handbook" / "handbook_tree.json"

    @property
    def glossary_file(self) -> Path:
        return self.raw / "glossary" / "glossary.json"

    @property
    def db_file(self) -> Path:
        return self.root / "data" / "db" / "fca.db"

    @property
    def log_dir(self) -> Path:
        return self.root / "logs"

    def chapter_file(self, sourcebook_id: str, chapter_id: str) -> Path:
        return self.raw / "handbook" / sourcebook_id / f"{chapter_id}_provision.json"

    def rel(self, path: Path) -> str:
        """Path relative to the project root, with forward slashes (stored in the DB)."""
        return path.resolve().relative_to(self.root.resolve()).as_posix()

    def abs(self, rel_path: str) -> Path:
        return self.root / rel_path


PATHS = Paths(STORAGE_DIR)


@dataclass(frozen=True)
class Settings:
    base_url: str
    token: str
    timeline_date: str
    delay_seconds: float
    timeout_seconds: float
    retries: int


def load_settings(require_api: bool = True) -> Settings:
    load_dotenv(ROOT / ".env")
    base_url = os.getenv("FCA_API_BASE_URL", "").strip().rstrip("/")
    token = os.getenv("FCA_API_TOKEN", "").strip()
    if require_api and (not base_url or not token):
        raise ConfigError("FCA_API_BASE_URL and FCA_API_TOKEN must be set in .env")
    return Settings(
        base_url=base_url,
        token=token,
        timeline_date=os.getenv("FCA_TIMELINE_DATE", "").strip() or date.today().isoformat(),
        delay_seconds=float(os.getenv("FCA_DELAY_SECONDS", "1")),
        timeout_seconds=float(os.getenv("FCA_TIMEOUT_SECONDS", "120")),
        retries=int(os.getenv("FCA_RETRIES", "4")),
    )
