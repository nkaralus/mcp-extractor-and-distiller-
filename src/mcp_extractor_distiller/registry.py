"""Curated repo registry: which repos exist, and what extraction is allowed for each."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import BaseModel

MODES = ("mine_and_distill", "infrastructure_reference", "failure_traps_only")
DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "repo_registry.json"


class RepoEntry(BaseModel):
    name: str
    mode: str
    notes: str = ""
    remote: str = ""


class Registry(BaseModel):
    base: str = "~"
    repos: List[RepoEntry]

    def resolve(self, name: str) -> Optional[Path]:
        """Directory of a registered repo, or None when it is not on disk."""
        base = Path(os.environ.get("MED_REPOS_BASE") or os.path.expanduser(self.base))
        p = base / name
        return p if p.is_dir() else None

    def get(self, name: str) -> RepoEntry:
        for r in self.repos:
            if r.name.lower() == name.lower():
                return r
        raise KeyError(f"repo {name!r} is not registered")


def load_registry(path: Optional[Path] = None) -> Registry:
    data = json.loads(Path(path or os.environ.get("MED_REGISTRY") or DEFAULT_PATH).read_text(encoding="utf-8"))
    reg = Registry(base=data.get("base", "~"), repos=[RepoEntry(**r) for r in data["repos"]])
    bad = [r.name for r in reg.repos if r.mode not in MODES]
    if bad:
        raise ValueError(f"unknown mode for {bad}")
    return reg
