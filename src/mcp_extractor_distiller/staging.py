"""Registry-driven batch mining. Everything lands in review_staging as under_review; nothing is promoted here."""
from __future__ import annotations

import contextlib
from typing import Any, Callable, Dict, List, Optional

from . import ast_miner, qwen_distiller as qd, rag_clients as rc
from .bus_gates import Bus
from .models import Capability, DistilledPattern
from .registry import Registry, RepoEntry


def _rank(c: Capability) -> int:
    return len(c.lessons) * 2 + len(c.asserts)


def select(caps: List[Capability], mode: str, max_per_repo: int) -> List[Capability]:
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
               notes_fn: Callable[[str], List[str]], write: Callable[[DistilledPattern], Any]) -> Dict[str, Any]:
    frame = bus.frame("stage_repo", "%LegacySource")

    def handler() -> List[DistilledPattern]:
        out: List[DistilledPattern] = []
        seen: Dict[str, int] = {}
        skipped = 0
        for cap in select(ast_miner.mine_repo(root), entry.mode, max_per_repo):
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
        notes = notes_fn(entry.name)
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
                notes_fn: Callable[[str], List[str]], write: Callable[[DistilledPattern], Any]) -> Dict[str, Any]:
    entries = [reg.get(n) for n in names] if names else list(reg.repos)
    report: List[Dict[str, Any]] = []
    with (qd.qwen_server() if use_qwen else contextlib.nullcontext(None)) as complete:
        for e in entries:
            root = reg.resolve(e.name)
            if root is None:
                report.append({"repo": e.name, "mode": e.mode, "status": "missing_on_disk"})
                continue
            try:
                report.append(stage_repo(bus, e, root, complete, max_per_repo, notes_fn, write))
            except Exception as ex:  # one bad repo must not stop the batch
                report.append({"repo": e.name, "mode": e.mode, "status": "error", "error": str(ex)[:300]})
    return {"results": report}
