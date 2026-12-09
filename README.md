# mcp-extractor-and-distiller

Mine legacy repos, distill proven logic into clean-room specs, store them in RAG 2, and transplant clean modules.

Tools: `list_registered_repos`, `batch_mine_and_stage`, `mine_repo_capabilities`, `distill_to_rag2`,
`get_clean_blueprint`, `transplant_clean_module`.

## Review workflow
1. `config/repo_registry.json` lists each repo with a mode: `mine_and_distill`, `infrastructure_reference`
   (read-only contracts, never transplantable) or `failure_traps_only` (lessons only, transplant blocked).
   Repos resolve under `MED_REPOS_BASE` (default `~`); missing ones are reported as `missing_on_disk`.
2. `batch_mine_and_stage` mines code plus RAG 1 failure notes and writes every candidate to RAG 2 domain
   `review_staging` with `status="under_review"`. Nothing is promoted automatically.
3. A human approves an entry in RAG 2 (it moves to `distilled_patterns`, `status="approved"`).
4. `get_clean_blueprint` and `transplant_clean_module` fail closed (`NotApproved`) for anything else, and for
   approved cards that are not transplantable.

Pipeline for every tool: `MuleValidator -> GI_1..GI_3 -> Handler -> Verify -> Commit/Rollback` on subnet `10.2.2.0/24`
(nodes `%LegacySource`, `%QwenDistiller`, `%RagTopology`, `%CleanTarget`).

## Setup
    python -m venv .venv && .venv/Scripts/pip install -e ../mule-protocol -e ../engine-telemetry-bus -e ".[dev]"
    .venv/Scripts/pytest

## Environment
- `MED_RAG1` (default `http://127.0.0.1:8765`, GET only), `MED_RAG2` (default `http://127.0.0.1:8768`)
- `MED_LLAMA_SERVER`, `MED_QWEN_MODEL`: needed only for `use_qwen=true`. Qwen runs on :8082 and is stopped in `finally`.

## RAG 2 requirement
RAG 2 must accept the domains `review_staging` and `distilled_patterns` and expose approve/reject; until the
mule-protocol `bridge/rag2_store.py` change lands, staging writes return HTTP 400.
