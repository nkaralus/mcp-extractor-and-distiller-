"""Registry-driven batch mining. Everything lands in review_staging as under_review; nothing is promoted here."""
from __future__ import annotations

import contextlib
import re
from typing import Any, Callable, Dict, List, Optional

from . import ast_miner, qwen_distiller as qd, rag_clients as rc
from .bus_gates import Bus
from .models import Capability, DistilledPattern
from .registry import Registry, RepoEntry


def _rank(c: Capability) -> int:
    return len(c.lessons) * 2 + len(c.asserts)


def select(caps: List[Capability], mode: str, max_per_repo: int, name_filter: str = "",
           public_only: bool = False) -> List[Capability]:
    if public_only:
        caps = [c for c in caps if not c.name.startswith("_")]
    if name_filter:
        caps = [c for c in caps if name_filter.lower() in c.name.lower()]
    if mode == "failure_traps_only":
        caps = [c for c in caps if c.lessons]
    return sorted(caps, key=_rank, reverse=True)[:max_per_repo]


def lessons_card(entry: RepoEntry, notes: List[str]) -> DistilledPattern:
    return DistilledPattern(
        id=qd._slug(entry.name + "-rag1-lessons"), title=f"{entry.name} RAG 1 failure notes",
        summary=f"Failure notes recorded for {entry.name} in the read-only archive.", source_repo=entry.name,
        source_files=[], signature="n/a", invariants=["Avoid every recorded failure trap."], failure_traps=notes,
        verification_tests=["A new design is checked against each trap."], status="under_review",
        transplantable=False, registry_mode=entry.mode)


def stage_repo(bus: Bus, entry: RepoEntry, root, complete: Optional[qd.Completer], max_per_repo: int,
               notes_fn: Callable[[str], List[str]], write: Callable[[DistilledPattern], Any],
               file_filter: Optional[List[str]] = None, name_filter: str = "", public_only: bool = False) -> Dict[str, Any]:
    if entry.mode == "docs_reference":
        return {"repo": entry.name, "mode": entry.mode, "status": "docs_only_skipped"}
    frame = bus.frame("stage_repo", "%LegacySource")

    def handler() -> List[DistilledPattern]:
        out: List[DistilledPattern] = []
        seen: Dict[str, int] = {}
        skipped = 0
        for cap in select(ast_miner.mine_repo(root, file_filter=file_filter), entry.mode, max_per_repo, name_filter, public_only):
            try:
                pat = qd.distill(cap, root, complete)
            except qd.DistillError:
                skipped += 1
                continue
            n = seen.get(pat.id, 0)
            seen[pat.id] = n + 1
            pat = pat.model_copy(update={"id": pat.id if n == 0 else f"{pat.id[:58]}-{n}"})
            out.append(pat.model_copy(update={
                "status": "under_review", "registry_mode": entry.mode,
                "transplantable": entry.mode == "mine_and_distill"}))
        notes = [] if (file_filter or name_filter or public_only) else notes_fn(entry.name)  # repo-wide notes are off-target when scoped
        if notes:
            out.append(lessons_card(entry, notes))
        handler.skipped = skipped  # type: ignore[attr-defined]
        return out

    def verify(pats: List[DistilledPattern]) -> None:
        for p in pats:
            if p.status != "under_review":
                raise ValueError("only under_review candidates may be staged")

    def commit(pats: List[DistilledPattern]) -> int:
        for p in pats:
            write(p)
        return len(pats)

    n = bus.run(frame, paths=(), fs_op="read", handler=handler, verify=verify, commit=commit)
    return {"repo": entry.name, "mode": entry.mode, "staged": n, "skipped_unverified": getattr(handler, "skipped", 0)}


def batch_stage(reg: Registry, names: Optional[List[str]], use_qwen: bool, max_per_repo: int, bus: Bus,
                notes_fn: Callable[[str], List[str]], write: Callable[[DistilledPattern], Any],
                file_filter: Optional[List[str]] = None, name_filter: str = "", public_only: bool = False) -> Dict[str, Any]:
    entries = [reg.get(n) for n in names] if names else list(reg.repos)
    report: List[Dict[str, Any]] = []
    with (qd.qwen_server() if use_qwen else contextlib.nullcontext(None)) as complete:
        for e in entries:
            root = reg.resolve(e.name)
            if root is None:
                report.append({"repo": e.name, "mode": e.mode, "status": "missing_on_disk"})
                continue
            try:
                report.append(stage_repo(bus, e, root, complete, max_per_repo, notes_fn, write,
                                         file_filter, name_filter, public_only))
            except Exception as ex:  # one bad repo must not stop the batch
                report.append({"repo": e.name, "mode": e.mode, "status": "error", "error": str(ex)[:300]})
    return {"results": report}


def resolve_approved_id(ref: str, rows: List[Dict[str, Any]]) -> str:
    """Accept a full row id, an id without the 'distilled_patterns:' prefix, or the symbol title; fail on ambiguity."""
    slug = qd._slug(ref)
    hits = [r["id"] for r in rows if ref in (r["id"], r["id"].split(":", 1)[-1], r.get("title"))]
    if not hits:  # bare symbol or slug: match the id's tail after the repo prefix
        hits = [r["id"] for r in rows if r["id"].split(":", 1)[-1].endswith("-" + slug)]
    if len(hits) != 1:
        raise KeyError(f"{ref!r} matches {len(hits)} approved patterns")
    return hits[0]


def enrich_one(bus: Bus, reg: Registry, row_id: str, complete: qd.Completer,
               write: Callable[..., Any] = rc.rag2_write,
               notes_fn: Callable[[str], List[str]] = lambda repo: []) -> Dict[str, Any]:
    """Re-distill an APPROVED pattern in place. Keeps id, status approved and transplantable; replaces content."""
    old = rc.rag2_get_approved(row_id)
    root = reg.resolve(old.source_repo)
    if root is None or not old.source_files:
        raise qd.DistillError(f"source repo {old.source_repo!r} not on disk")
    cap = next((c for c in ast_miner.mine_repo(root) if c.path == old.source_files[0] and c.name == old.title), None)
    if cap is None:
        raise qd.DistillError(f"{old.title} no longer found in {old.source_files[0]}")
    frame = bus.frame("enrich_pattern", "%QwenDistiller")

    def handler() -> DistilledPattern:
        new = qd.distill(cap, root, complete, notes_fn(old.source_repo))
        return new.model_copy(update={"id": old.id, "status": "approved", "transplantable": old.transplantable,
                                      "registry_mode": old.registry_mode})

    def verify(p: DistilledPattern) -> None:
        no_args = re.search(r"\(\s*\)", p.signature) is not None or p.signature.startswith("class ")
        if p.distiller != "qwen" or not p.outputs or not (p.inputs or no_args):
            raise ValueError("enrichment must be qwen-made with outputs, and inputs unless the signature takes none")

    def commit(p: DistilledPattern) -> str:
        write(p, rc.APPROVED, entry_id=row_id)
        return p.id

    bus.run(frame, paths=(old.source_files[0],), fs_op="read", fs_root=root, handler=handler, verify=verify,
            commit=commit)
    return {"id": row_id, "title": old.title, "enriched": True}
