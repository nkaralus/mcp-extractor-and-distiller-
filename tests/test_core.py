import json
from pathlib import Path

import pytest

from mcp_extractor_distiller import ast_miner, clean_transplant as ct, qwen_distiller as qd
from mcp_extractor_distiller.bus_gates import Bus, BusRejected

SRC = '''
def clamp(x: int, lo: int = 0) -> int:
    """Clamp x."""
    # NEVER let lo exceed hi: caused a crash in v1
    assert lo >= 0
    return max(x, lo)
'''


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "m.py").write_text(SRC)
    (tmp_path / "bad.py").write_text("def (:")
    return tmp_path


def test_mine_finds_signature_and_lessons(repo):
    caps = ast_miner.mine_repo(repo)
    c = next(c for c in caps if c.name == "clamp")
    assert c.signature == "def clamp(x: int, lo: int=...) -> int"
    assert "assert lo >= 0" in c.asserts and any("NEVER" in l for l in c.lessons)


def test_bus_frame_is_single_line_ascii_and_valid():
    f = Bus().frame("mine_repo", "%LegacySource")
    assert "\n" not in f.raw and f.raw.isascii() and f.block["subnet"] == "10.2.2.0/24"


def test_bus_rejects_unknown_node_and_traversal():
    b = Bus()
    with pytest.raises(BusRejected):
        b.frame("mine_repo", "%Nope")
    f = b.frame("mine_repo", "%LegacySource")
    with pytest.raises(BusRejected):
        b.run(f, paths=("../x",), handler=lambda: 1, verify=lambda r: None, commit=lambda r: r)


def test_bus_rolls_back_on_verify_failure():
    b, hit = Bus(), []
    f = b.frame("distill_pattern", "%QwenDistiller")

    def bad(_):
        raise ValueError("no")
    with pytest.raises(ValueError):
        b.run(f, handler=lambda: 1, verify=bad, commit=lambda r: hit.append("c"), rollback=lambda: hit.append("r"))
    assert hit == ["r"]


def test_distill_heuristic_and_fake_qwen(repo):
    cap = next(c for c in ast_miner.mine_repo(repo) if c.name == "clamp")
    assert qd.distill(cap, repo).distiller == "heuristic"
    good = json.dumps({"summary": "s", "source_file": "m.py", "invariants": ["i"], "failure_traps": ["t"],
                       "verification_tests": ["v"]})
    assert qd.distill(cap, repo, lambda p, g: good).distiller == "qwen"
    bad = good.replace("m.py", "ghost.py")
    with pytest.raises(qd.DistillError):
        qd.distill(cap, repo, lambda p, g: bad)


def test_gbnf_restricts_paths():
    g = qd.pattern_gbnf(["a/b.py"])
    assert "a/b.py" in g and g.startswith("root ::=")
    assert 'path ::= "\\"a/b.py\\""' in g  # emits a JSON-quoted string, not backslash-quote


def test_transplant_renders_clean_and_blocks_copy(repo):
    cap = next(c for c in ast_miner.mine_repo(repo) if c.name == "clamp")
    pat = qd.distill(cap, repo)
    mod = ct.render_module(pat)
    ct.check_clean(mod, [SRC])
    with pytest.raises(ct.TransplantError):
        ct.check_clean("x = 1  # " + "A" * 50, ["A" * 50 + "\n"] and ["x = 1  # " + "A" * 50])
    with pytest.raises(ct.TransplantError):
        ct.check_clean("p = 'C:\\foo'")
    with pytest.raises(ct.TransplantError):
        ct.resolve_target(repo, "../evil")


def test_qwen_server_refuses_without_env(monkeypatch):
    monkeypatch.delenv("MED_LLAMA_SERVER", raising=False)
    with pytest.raises(qd.DistillError):
        with qd.qwen_server():
            pass


def test_server_registers_tools():
    import asyncio
    from mcp_extractor_distiller.server import mcp
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert names == {"mine_repo_capabilities", "distill_to_rag2", "get_clean_blueprint", "transplant_clean_module",
                     "list_registered_repos", "batch_mine_and_stage", "enrich_approved_patterns",
                     "sync_repo_catalog"}


def test_prompt_includes_body_and_notes_but_body_is_never_persisted(repo):
    cap = next(c for c in ast_miner.mine_repo(repo) if c.name == "clamp")
    prompt = qd.build_prompt(cap, ["old crash note"])
    assert "return max(x, lo)" in prompt and "old crash note" in prompt and "\n" in prompt
    assert "body" not in cap.model_dump()


def test_gbnf_lets_inputs_be_empty_but_not_outputs():
    g = qd.pattern_gbnf(["a.py"])
    assert 'arr0 ::= "[" ws (str' in g and 'inputs\\":" ws arr0' in g and 'outputs\\":" ws arr ' in g
