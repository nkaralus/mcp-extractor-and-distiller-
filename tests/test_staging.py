import json

import pytest

from mcp_extractor_distiller import rag_clients as rc, staging
from mcp_extractor_distiller.bus_gates import Bus
from mcp_extractor_distiller.registry import Registry, RepoEntry, load_registry

GOOD = '''
def alpha(x: int) -> int:
    """Alpha."""
    # NEVER pass negatives: crashed v1
    assert x >= 0
    return x


def beta(y):
    return y
'''


class FakeRag2:
    def __init__(self):
        self.rows = {}

    def __call__(self, url, data=None, timeout=10.0):
        if url.endswith("/api/rag2/write"):
            self.rows[data["id"]] = data
            return {"ok": True}
        if url.endswith("/api/rag2/search"):
            return {"results": [r for r in self.rows.values() if data["query"] in r["id"]]}
        raise AssertionError(url)


@pytest.fixture
def fake(monkeypatch):
    f = FakeRag2()
    monkeypatch.setattr(rc, "_req", f)
    return f


@pytest.fixture
def base(tmp_path, monkeypatch):
    for n in ("proj", "traps", "infra"):
        (tmp_path / n).mkdir()
        (tmp_path / n / "m.py").write_text(GOOD)
    monkeypatch.setenv("MED_REPOS_BASE", str(tmp_path))
    return tmp_path


def reg():
    return Registry(repos=[RepoEntry(name="proj", mode="mine_and_distill"),
                           RepoEntry(name="traps", mode="failure_traps_only"),
                           RepoEntry(name="infra", mode="infrastructure_reference"),
                           RepoEntry(name="ghost", mode="mine_and_distill")])


def stage(fake, names=None, notes=lambda r: []):
    return staging.batch_stage(reg(), names, False, 25, Bus(), notes, lambda p: rc.rag2_write(p, rc.STAGING))


def test_shipped_registry_loads_with_all_modes():
    r = load_registry()
    modes = {e.mode for e in r.repos}
    assert modes == {"mine_and_distill", "infrastructure_reference", "failure_traps_only", "docs_reference"}
    assert len(r.repos) == 28
    from collections import Counter
    assert Counter(e.role for e in r.repos) == {"active_infrastructure": 10, "mine_and_distill": 14,
                                                 "failure_traps_only": 2, "roadmap_and_docs": 2}
    assert all(e.remote.startswith("https://github.com/nkaralus/") and e.summary and e.when_to_use and e.do_not_use
               for e in r.repos)
    import re
    assert not any(re.search(r"(?<![A-Za-z])[A-Za-z]:[\/]", v) for e in r.repos for v in e.model_dump().values() if isinstance(v, str))  # no drive letters


def test_everything_lands_in_staging_under_review(fake, base):
    out = stage(fake)
    assert {x["repo"]: x.get("status") for x in out["results"]}["ghost"] == "missing_on_disk"
    assert fake.rows and all(r["domain"] == "review_staging" for r in fake.rows.values())
    assert all(r["payload"]["status"] == "under_review" for r in fake.rows.values())


def test_modes_set_transplantable_and_traps_filter(fake, base):
    stage(fake)
    by_repo = {}
    for r in fake.rows.values():
        by_repo.setdefault(r["payload"]["source_repo"], []).append(r["payload"])
    assert all(p["transplantable"] for p in by_repo["proj"]) and len(by_repo["proj"]) == 2
    assert all(not p["transplantable"] for p in by_repo["infra"])
    assert [p["title"] for p in by_repo["traps"]] == ["alpha"]  # only the function with a lesson


def test_rag1_notes_become_trap_card(fake, base):
    stage(fake, ["proj"], notes=lambda r: ["note one"])
    card = fake.rows["proj-rag1-lessons"]["payload"]
    assert card["failure_traps"] == ["note one"] and not card["transplantable"]


def test_unregistered_name_is_an_error():
    with pytest.raises(KeyError):
        staging.batch_stage(reg(), ["nope"], False, 5, Bus(), lambda r: [], lambda p: None)


def test_staged_entry_fails_closed(fake, base):
    stage(fake, ["proj"])
    with pytest.raises(rc.NotApproved):
        rc.rag2_get_approved("proj-alpha")


def test_approved_entry_passes_and_trap_card_still_blocked(fake, base, tmp_path):
    from mcp_extractor_distiller import server
    stage(fake, ["proj", "infra"])
    for pid in ("proj-alpha", "infra-alpha"):  # simulate the human approval endpoint
        row = fake.rows[pid]
        row["domain"], row["payload"]["status"] = "distilled_patterns", "approved"
    assert rc.rag2_get_approved("proj-alpha").status == "approved"
    out = tmp_path / "new"
    res = json.loads(server.transplant_clean_module("proj-alpha", str(out), "alpha_mod", False, ""))
    assert (out / res["module"]).exists()
    with pytest.raises(rc.NotApproved):
        server.transplant_clean_module("infra-alpha", str(out), "infra_mod", False, "")
    with pytest.raises(rc.NotApproved):
        server.transplant_clean_module("proj-beta", str(out), "beta_mod", False, "")  # still under review


def test_distill_to_rag2_goes_through_bus_into_staging(fake, base):
    from mcp_extractor_distiller import server
    res = json.loads(server.distill_to_rag2(str(base / "proj"), "m.py", "alpha", False))
    assert fake.rows["proj-alpha"]["domain"] == "review_staging" and res["pattern"]["status"] == "under_review"


def test_list_registered_repos_reports_disk(base):
    from mcp_extractor_distiller import server
    rows = {r["name"]: r["on_disk"] for r in json.loads(server.list_registered_repos())}
    assert rows["bedrock-forge-mcp"] is False and len(rows) == 28  # base is a tmp dir, nothing registered exists


def test_resolve_approved_id_forms_and_ambiguity():
    rows = [{"id": "distilled_patterns:repo-a-apply-shapes", "title": "apply_shapes"},
            {"id": "distilled_patterns:repo-b-apply-shapes", "title": "apply_shapes"},
            {"id": "distilled_patterns:repo-a-forge-bus", "title": "ForgeBus"}]
    assert staging.resolve_approved_id("ForgeBus", rows).endswith("forge-bus")
    assert staging.resolve_approved_id("forge-bus", rows).endswith("forge-bus")
    with pytest.raises(KeyError):
        staging.resolve_approved_id("apply_shapes", rows)  # ambiguous: fail closed
    with pytest.raises(KeyError):
        staging.resolve_approved_id("nope", rows)


def test_aliases_resolve_and_docs_repos_are_never_mined(base):
    r = load_registry()
    assert r.get("air-ship-mincraft-addon").name == "bedrock-airship"
    assert r.get("bedrock-odyssey-shaders-failed").mode == "failure_traps_only"
    docs = next(e for e in r.repos if e.role == "roadmap_and_docs")
    out = staging.stage_repo(Bus(), docs, base, None, 5, lambda n: [], lambda p: 1 / 0)
    assert out["status"] == "docs_only_skipped"


def test_catalog_cards_carry_role_path_and_rules(base):
    from mcp_extractor_distiller import catalog
    r = load_registry()
    rows = []
    res = catalog.sync(r, rows.append)
    ids = {c["id"] for c in rows}
    assert res["written"] == 29 and "repo_catalog:all" in ids and "repo_catalog:bedrock-airship" in ids
    c = next(c for c in rows if c["id"] == "repo_catalog:cascade-godot")
    assert c["payload"]["state"] == "remote_only" and c["payload"]["local_path"] is None
    assert c["domain"] == "repo_catalog" and c["do_not_use"]


def test_file_and_name_filters_scope_the_batch(fake, base):
    (base / "proj" / "scene_tree.py").write_text("def gamma(z):\n    assert z\n    return z\n")
    scoped = lambda **kw: staging.batch_stage(reg(), ["proj"], False, 25, Bus(), lambda r: ["trap"],
                                              lambda p: rc.rag2_write(p, rc.STAGING), **kw)
    scoped(file_filter=["SCENE_TREE"])
    assert [r["payload"]["title"] for r in fake.rows.values()] == ["gamma"]  # case-insensitive, no RAG 1 notes card
    fake.rows.clear()
    scoped(name_filter="ALPHA")
    assert [r["payload"]["title"] for r in fake.rows.values()] == ["alpha"]
    fake.rows.clear()
    scoped()
    assert len(fake.rows) == 4  # unscoped: alpha, beta, gamma + the RAG 1 notes card


def test_public_only_drops_private_helpers(fake, base):
    (base / "proj" / "priv.py").write_text("def pub(a):\n    assert a\n    return a\n\n\ndef _hidden(a):\n    assert a\n    return a\n")
    staging.batch_stage(reg(), ["proj"], False, 25, Bus(), lambda r: [], lambda p: rc.rag2_write(p, rc.STAGING),
                        ["priv.py"], "", True)
    assert [r["payload"]["title"] for r in fake.rows.values()] == ["pub"]


def test_bare_id_resolves_to_prefixed_approved_entry_but_never_staging(fake, base):
    stage(fake, ["proj"])
    for pid in ("proj-alpha", "proj-beta"):  # real RAG 2 ids carry their domain prefix
        row = fake.rows.pop(pid)
        row["id"] = f"review_staging:{pid}"
        fake.rows[row["id"]] = row
    row = dict(fake.rows["review_staging:proj-alpha"])
    row["id"], row["domain"] = "distilled_patterns:proj-alpha", "distilled_patterns"
    row["payload"] = dict(row["payload"], status="approved")
    fake.rows[row["id"]] = row
    assert rc.rag2_get_approved("proj-alpha").status == "approved"            # bare id auto-resolves
    assert rc.rag2_get_approved("distilled_patterns:proj-alpha").status == "approved"
    with pytest.raises(KeyError):                                              # a staged id is never reachable bare
        rc.rag2_get_approved("proj-beta")
    with pytest.raises(rc.NotApproved):                                        # prefixed staging id: fail closed
        rc.rag2_get_approved("review_staging:proj-beta")
