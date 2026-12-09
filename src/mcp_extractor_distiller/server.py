"""MCP server exposing four non-overlapping tools. Every write passes the bus state machine."""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from . import ast_miner, clean_transplant as ct, qwen_distiller as qd, rag_clients as rc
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
    """Distill one mined capability into a DistilledPattern and write it to RAG 2 (domain distilled_patterns).

    WHEN TO USE: after mine_repo_capabilities, once per capability worth keeping.
    DO NOT USE: to read patterns back (use get_clean_blueprint), or on a symbol you have not mined.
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

    pat = _bus.run(frame, paths=(path,), fs_op="read", handler=handler, verify=lambda p: None,
                   commit=lambda p: p)
    res = rc.rag2_write(pat)
    return json.dumps({"written": res, "pattern": pat.model_dump()})


@mcp.tool()
def get_clean_blueprint(
    pattern_id: str = Field(description="Kebab-case id returned by distill_to_rag2, e.g. 'slice-and-clearance-audit'."),
) -> str:
    """Fetch one DistilledPattern (invariants, failure traps, verification tests) from RAG 2.

    WHEN TO USE: before writing or transplanting a module, to learn the invariants it must satisfy.
    DO NOT USE: to search legacy repos (use mine_repo_capabilities) or to create patterns (distill_to_rag2).
    """
    frame = _bus.frame("get_blueprint", "%RagTopology")
    pat = _bus.run(frame, fs_op="read", handler=lambda: rc.rag2_get(pattern_id), verify=lambda p: None,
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
    """Write a clean-room module stub plus test stubs from a RAG 2 pattern into a new project.

    WHEN TO USE: to start a clean rewrite whose contract comes from a distilled pattern.
    DO NOT USE: to copy legacy code (it refuses verbatim legacy lines, drive letters and shim markers), or to
    edit existing files (use overwrite only for a module this tool created).
    """
    pat = rc.rag2_get(pattern_id)
    out = ct.resolve_target(Path(target_dir), module_name)
    test_out = out.parent / f"test_{module_name}.py"
    legacy = []
    if legacy_repo_root:
        root = _repo(legacy_repo_root)
        legacy = [(root / f).read_text(encoding="utf-8") for f in pat.source_files if (root / f).is_file()]
    frame = _bus.frame("transplant_module", "%CleanTarget")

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

    res = _bus.run(frame, paths=(f"{module_name}.py",), fs_op="write", handler=handler, verify=verify, commit=commit)
    return json.dumps(res)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
