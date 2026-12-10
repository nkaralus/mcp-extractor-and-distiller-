"""MCP server exposing four non-overlapping tools. Every write passes the bus state machine."""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from . import catalog, ast_miner, clean_transplant as ct, qwen_distiller as qd, rag_clients as rc, staging
from .registry import load_registry
from .bus_gates import Bus, BusRejected
from .models import Capability

mcp = MCPServer("mcp-extractor-and-distiller")
_bus = Bus()


def _repo(root: str) -> Path:
    p = Path(root).expanduser().resolve()
    if not p.is_dir():
        raise ValueError(f"repo_root is not a directory: {root}")
    return p


@mcp.tool()
def mine_repo_capabilities(
    repo_root: str = Field(description="Absolute path of the legacy repo to read (never modified)."),
    name_filter: str = Field(default="", description="Case-insensitive substring to keep only matching symbol names."),
    max_files: int = Field(default=400, ge=1, le=2000, description="Cap on files scanned."),
    limit: int = Field(default=50, ge=1, le=500, description="Max capabilities returned."),
) -> str:
    """Read-only AST scan of a legacy repo: functions, classes, signatures, guards and lesson comments.

    WHEN TO USE: first step, to find what a legacy repo can do before distilling it.
    DO NOT USE: to write anything, to query RAG, or on code you intend to copy; output is facts, not source.
    Returns JSON list of Capability objects.
    """
    root = _repo(repo_root)
    frame = _bus.frame("mine_repo", "%LegacySource")
    caps = _bus.run(frame, paths=(), fs_op="read", handler=lambda: ast_miner.mine_repo(root, max_files),
                    verify=lambda c: None, commit=lambda c: c)
    nf = name_filter.lower()
    caps = [c for c in caps if nf in c.name.lower()][:limit]
    return json.dumps([c.model_dump() for c in caps])


@mcp.tool()
def distill_to_rag2(
    repo_root: str = Field(description="Absolute path of the legacy repo the capability came from."),
    path: str = Field(description="Repo-relative path from mine_repo_capabilities, forward slashes."),
    name: str = Field(description="Exact symbol name from mine_repo_capabilities."),
    use_qwen: bool = Field(default=False, description="True starts ephemeral Qwen on :8082 (needs MED_LLAMA_SERVER and "
                                                      "MED_QWEN_MODEL); False uses the deterministic heuristic."),
) -> str:
    """Distill one mined capability and write it to RAG 2 `review_staging` with status under_review.

    WHEN TO USE: after mine_repo_capabilities, for one hand-picked capability.
    DO NOT USE: to read patterns back (use get_clean_blueprint), to bulk-process repos (use batch_mine_and_stage),
    or on a symbol you have not mined. Nothing is promoted: a human approves it into distilled_patterns.
    File path and AST signature are verified before anything is written; RAG 1 is never written.
    """
    root = _repo(repo_root)
    cap: Optional[Capability] = next((c for c in ast_miner.mine_repo(root) if c.path == path and c.name == name), None)
    if cap is None:
        raise ValueError(f"no capability {name!r} in {path!r}; run mine_repo_capabilities first")
    frame = _bus.frame("distill_pattern", "%QwenDistiller")

    def handler():
        if use_qwen:
            with qd.qwen_server() as complete:
                return qd.distill(cap, root, complete)
        return qd.distill(cap, root, None)

    pat = _bus.run(frame, paths=(path,), fs_op="read", fs_root=root, handler=handler, verify=lambda p: None,
                   commit=lambda p: p)
    res = rc.rag2_write(pat, rc.STAGING)
    return json.dumps({"written": res, "pattern": pat.model_dump()})


@mcp.tool()
def get_clean_blueprint(
    pattern_id: str = Field(description="Kebab-case id returned by distill_to_rag2, e.g. 'slice-and-clearance-audit'."),
) -> str:
    """Fetch one APPROVED DistilledPattern (invariants, failure traps, verification tests) from RAG 2.

    WHEN TO USE: before writing or transplanting a module, to learn the invariants it must satisfy.
    DO NOT USE: to search legacy repos (use mine_repo_capabilities), to create patterns (distill_to_rag2), or to
    read items under review. Fails closed with NotApproved unless the entry is in distilled_patterns with
    status approved.
    """
    frame = _bus.frame("get_blueprint", "%RagTopology")
    pat = _bus.run(frame, fs_op="read", handler=lambda: rc.rag2_get_approved(pattern_id), verify=lambda p: None,
                   commit=lambda p: p)
    return pat.model_dump_json()


@mcp.tool()
def transplant_clean_module(
    pattern_id: str = Field(description="Pattern id in RAG 2."),
    target_dir: str = Field(description="Absolute directory of the NEW project package to write into."),
    module_name: str = Field(description="snake_case module file name without .py, e.g. 'slice_audit'."),
    overwrite: bool = Field(default=False, description="Allow replacing an existing module file."),
    legacy_repo_root: str = Field(default="", description="Optional absolute path of the legacy repo; enables the "
                                  "verbatim-copy guard against the pattern's source files."),
) -> str:
    """Write a clean-room module stub plus test stubs from an APPROVED RAG 2 pattern into a new project.

    WHEN TO USE: to start a clean rewrite whose contract comes from an approved, transplantable pattern.
    DO NOT USE: on review_staging items, trap cards or infrastructure reference cards (all fail closed).
    DO NOT USE: to copy legacy code (it refuses verbatim legacy lines, drive letters and shim markers), or to
    edit existing files (use overwrite only for a module this tool created).
    """
    pat = rc.rag2_get_approved(pattern_id)
    if not pat.transplantable:
        raise rc.NotApproved(f"{pattern_id!r} is a {pat.registry_mode or 'non-transplantable'} card: transplant blocked")
    out = ct.resolve_target(Path(target_dir), module_name)
    test_out = out.parent / f"test_{module_name}.py"
    legacy = []
    if legacy_repo_root:
        root = _repo(legacy_repo_root)
        legacy = [(root / f).read_text(encoding="utf-8") for f in pat.source_files if (root / f).is_file()]
    frame = _bus.frame("transplant_module", "%CleanTarget")
    out.parent.mkdir(parents=True, exist_ok=True)

    def handler():
        if out.exists() and not overwrite:
            raise ct.TransplantError(f"{out.name} exists; pass overwrite=true")
        return ct.render_module(pat), ct.render_tests(pat, module_name)

    def verify(r):
        for text in r:
            ct.check_clean(text, legacy)

    def commit(r):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(r[0], encoding="utf-8", newline="\n")
        test_out.write_text(r[1], encoding="utf-8", newline="\n")
        return {"module": out.name, "tests": test_out.name}

    res = _bus.run(frame, paths=(f"{module_name}.py",), fs_op="write", fs_root=out.parent, handler=handler, verify=verify, commit=commit)
    return json.dumps(res)


@mcp.tool()
def list_registered_repos() -> str:
    """List the curated repos, their extraction mode, and whether each exists on disk.

    WHEN TO USE: before batch_mine_and_stage, to see names, modes (mine_and_distill, infrastructure_reference,
    failure_traps_only) and which repos are missing.
    DO NOT USE: to mine code (use mine_repo_capabilities) or to list RAG 2 entries.
    """
    reg = load_registry()
    rows = []
    for r in reg.repos:
        on_disk = reg.resolve(r.name) is not None
        rows.append({"name": r.name, "role": r.role, "mode": r.mode, "summary": r.summary, "notes": r.notes,
                     "on_disk": on_disk, "remote": r.remote,
                     "state": "on_disk" if on_disk else ("remote_only" if r.remote else "missing")})
    return json.dumps(rows)


@mcp.tool()
def batch_mine_and_stage(
    repo_names: Optional[List[str]] = Field(default=None, description="Registered repo names; null means every "
                                            "registered repo. See list_registered_repos."),
    use_qwen: bool = Field(default=False, description="True runs ephemeral Qwen on :8082 for the whole batch "
                           "(needs MED_LLAMA_SERVER and MED_QWEN_MODEL); False uses the deterministic heuristic."),
    max_per_repo: int = Field(default=25, ge=1, le=200, description="Highest-signal candidates kept per repo."),
    file_filter: Optional[List[str]] = Field(default=None, description="Case-insensitive substrings of repo-relative "
                                             "paths (e.g. ['scene_tree', 'contact_graph']); only matching files are "
                                             "mined. Null mines everything. Scoped runs skip the repo-wide RAG 1 notes card."),
    name_filter: str = Field(default="", description="Case-insensitive substring; keep only symbols whose name matches."),
    public_only: bool = Field(default=False, description="True drops `_`-prefixed private helpers so only public "
                              "contracts are staged."),
) -> str:
    """Mine registered repos plus RAG 1 failure notes and stage every candidate in RAG 2 `review_staging`.

    WHEN TO USE: bulk extraction. Candidates are written with status under_review; a human approves them.
    DO NOT USE: to promote or transplant (approval happens in RAG 2), or on unregistered paths (use
    mine_repo_capabilities). Failure-traps-only and infrastructure repos yield non-transplantable cards.
    Missing repos are reported, not fatal.
    """
    reg = load_registry()
    res = staging.batch_stage(reg, repo_names, use_qwen, max_per_repo, _bus, rc.rag1_notes,
                              lambda p: rc.rag2_write(p, rc.STAGING), file_filter, name_filter, public_only)
    return json.dumps(res)


@mcp.tool()
def enrich_approved_patterns(
    pattern_ids: Optional[List[str]] = Field(default=None, description="Approved patterns to enrich: full ids, ids "
                                             "without the 'distilled_patterns:' prefix, or symbol names. Null means "
                                             "every approved pattern still distilled by the heuristic."),
) -> str:
    """Re-distill APPROVED patterns with ephemeral Qwen (:8082) so summary, inputs, outputs and traps are rich.

    WHEN TO USE: after approval, to replace heuristic placeholders. Updates the card in place and keeps it approved.
    DO NOT USE: on review_staging items (approve them first) or without MED_LLAMA_SERVER / MED_QWEN_MODEL set.
    With no ids it re-distills every heuristic card; RAG 1 failure notes join the prompt when available.
    Qwen is always shut down afterwards. Per-pattern failures are reported, not fatal.
    """
    reg = load_registry()
    rows = rc.rag2_list(rc.APPROVED)
    out = []
    if pattern_ids is None:
        pattern_ids = [r["id"] for r in rows if (r.get("payload") or {}).get("distiller") == "heuristic"]
    cache: dict = {}

    def notes(repo: str):
        if repo not in cache:
            try:
                cache[repo] = rc.rag1_notes(repo)
            except Exception:  # RAG 1 unreachable: enrich without notes
                cache[repo] = []
        return cache[repo]
    with qd.qwen_server() as complete:
        for ref in pattern_ids:
            try:
                out.append(staging.enrich_one(_bus, reg, staging.resolve_approved_id(ref, rows), complete,
                                              notes_fn=notes))
            except Exception as ex:
                out.append({"ref": ref, "enriched": False, "error": str(ex)[:300]})
    return json.dumps({"results": out})


@mcp.tool()
def sync_repo_catalog() -> str:
    """Write one RAG 2 `repo_catalog` card per registered repo (role, paths, GitHub URL, when/do-not-use) plus an index.

    WHEN TO USE: after editing config/repo_registry.json, or after cloning a repo, so agents can look repos up in RAG 2.
    DO NOT USE: to mine code (mine_repo_capabilities / batch_mine_and_stage) or to change a repo's role (edit the
    registry file). Cards are overwritten by id, so it is safe to repeat.
    """
    res = catalog.sync(load_registry(), rc.rag2_write_raw)
    return json.dumps(res)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
