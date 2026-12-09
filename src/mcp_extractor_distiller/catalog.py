"""Repo catalog: one RAG 2 card per registered repo plus an index card, so any query returns role and path."""
from __future__ import annotations

from typing import Any, Callable, Dict, List

from .registry import Registry, RepoEntry

DOMAIN = "repo_catalog"


def card(reg: Registry, e: RepoEntry) -> Dict[str, Any]:
    root = reg.resolve(e.name)
    payload = {"name": e.name, "aliases": e.aliases, "role": e.role, "mode": e.mode, "language": e.language,
               "summary": e.summary, "local_path": str(root) if root else None, "github": e.remote,
               "state": "on_disk" if root else "remote_only", "when_to_use": e.when_to_use,
               "do_not_use": e.do_not_use, "notes": e.notes}
    title = f"{e.name} [{e.role}]"
    return {"id": f"{DOMAIN}:{e.name}", "domain": DOMAIN, "title": title,
            "when_to_use": f"{e.summary} USE WHEN: {e.when_to_use}", "do_not_use": e.do_not_use, "payload": payload}


def index_card(cards: List[Dict[str, Any]]) -> Dict[str, Any]:
    rows = [{k: c["payload"][k] for k in ("name", "role", "local_path", "github", "state")} for c in cards]
    return {"id": f"{DOMAIN}:all", "domain": DOMAIN, "title": "Repository catalog: all repos, roles and paths",
            "when_to_use": "Which repo does X / where does it live / is it active, legacy, quarantined or docs.",
            "do_not_use": "Not a code index; mine repos with mcp-extractor-and-distiller- instead.",
            "payload": {"count": len(rows), "repos": rows}}


def sync(reg: Registry, write: Callable[[Dict[str, Any]], Any]) -> Dict[str, Any]:
    cards = [card(reg, e) for e in reg.repos]
    for c in [*cards, index_card(cards)]:
        write(c)
    by_role: Dict[str, int] = {}
    for e in reg.repos:
        by_role[e.role] = by_role.get(e.role, 0) + 1
    return {"written": len(cards) + 1, "by_role": by_role}
