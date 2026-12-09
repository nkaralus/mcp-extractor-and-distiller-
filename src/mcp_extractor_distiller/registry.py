"""Curated repo registry: every repo, its operational role, and what extraction is allowed."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field

ROLES = ("active_infrastructure", "mine_and_distill", "failure_traps_only", "roadmap_and_docs")
ROLE_TO_MODE = {"active_infrastructure": "infrastructure_reference", "mine_and_distill": "mine_and_distill",
                "failure_traps_only": "failure_traps_only", "roadmap_and_docs": "docs_reference"}
MODES = tuple(ROLE_TO_MODE.values())
DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "repo_registry.json"


class RepoEntry(BaseModel):
    name: str
    role: str = ""
    mode: str = ""
    language: Optional[str] = None
    summary: str = ""
    when_to_use: str = ""
    do_not_use: str = ""
    local_dir: str = ""
    remote: str = ""
    aliases: List[str] = Field(default_factory=list)
    notes: str = ""

    def model_post_init(self, _ctx) -> None:
        if self.role and not self.mode:
            self.mode = ROLE_TO_MODE.get(self.role, "")
        if not self.local_dir:
            self.local_dir = self.name


class Registry(BaseModel):
    base: str = "~"
    repos: List[RepoEntry]

    def resolve(self, name: str) -> Optional[Path]:
        """Directory of a registered repo, or None when it is not cloned locally."""
        base = Path(os.environ.get("MED_REPOS_BASE") or os.path.expanduser(self.base))
        p = base / self.get(name).local_dir
        return p if p.is_dir() else None

    def get(self, name: str) -> RepoEntry:
        low = name.lower()
        for r in self.repos:
            if low == r.name.lower() or low in (a.lower() for a in r.aliases):
                return r
        raise KeyError(f"repo {name!r} is not registered")


def load_registry(path: Optional[Path] = None) -> Registry:
    data = json.loads(Path(path or os.environ.get("MED_REGISTRY") or DEFAULT_PATH).read_text(encoding="utf-8"))
    reg = Registry(base=data.get("base", "~"), repos=[RepoEntry(**r) for r in data["repos"]])
    bad = [r.name for r in reg.repos if r.mode not in MODES or (r.role and r.role not in ROLES)]
    if bad:
        raise ValueError(f"unknown role/mode for {bad}")
    names = [n.lower() for r in reg.repos for n in [r.name, *r.aliases]]
    if len(names) != len(set(names)):
        raise ValueError("duplicate repo name or alias in registry")
    return reg
