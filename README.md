# mcp-extractor-and-distiller

Mine legacy repos, distill proven logic into clean-room specs, store them in RAG 2, and transplant clean modules.

Tools: `mine_repo_capabilities` -> `distill_to_rag2` -> `get_clean_blueprint` -> `transplant_clean_module`.

Pipeline for every tool: `MuleValidator -> GI_1..GI_3 -> Handler -> Verify -> Commit/Rollback` on subnet `10.2.2.0/24`
(nodes `%LegacySource`, `%QwenDistiller`, `%RagTopology`, `%CleanTarget`).

## Setup
    python -m venv .venv && .venv/Scripts/pip install -e ../mule-protocol -e ../engine-telemetry-bus -e ".[dev]"
    .venv/Scripts/pytest

## Environment
- `MED_RAG1` (default `http://127.0.0.1:8765`, GET only), `MED_RAG2` (default `http://127.0.0.1:8768`)
- `MED_LLAMA_SERVER`, `MED_QWEN_MODEL`: needed only for `use_qwen=true`. Qwen runs on :8082 and is stopped in `finally`.

## RAG 2 requirement
RAG 2's `RAG2_DOMAINS` (mule-protocol `bridge/rag2_store.py`) must include `distilled_patterns`, or writes return HTTP 400.
