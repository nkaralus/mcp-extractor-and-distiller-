# mcp-extractor-and-distiller
- Never copy legacy source into a new project. Use the four MCP tools; patterns carry invariants, not code.
- RAG 1 (:8765) is read-only. Writes go to RAG 2 (:8768) domain `distilled_patterns` only.
- Node names are CamelCase with no underscores. Task frames are single-line ASCII JSON validated by MuleValidator.
- Qwen runs only inside `qwen_server()`; it must be stopped in `finally`.
- Run `pytest` before committing.
