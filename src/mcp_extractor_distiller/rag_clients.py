"""RAG 1 (read-only GET) and RAG 2 (write distilled_patterns). Endpoints are overridable for tests."""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from typing import Any, Dict, List

from .models import DistilledPattern

RAG1 = os.environ.get("MED_RAG1", "http://127.0.0.1:8765")
RAG2 = os.environ.get("MED_RAG2", "http://127.0.0.1:8768")
DOMAIN = "distilled_patterns"


def _req(url: str, data: Any = None, timeout: float = 10.0) -> Dict[str, Any]:
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/json"} if body else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"RAG HTTP {e.code}: {e.read().decode(errors='replace')[:300]}") from e


def rag1_query(q: str, base: str = RAG1) -> Dict[str, Any]:
    """Read-only. Only GET is ever issued against RAG 1."""
    return _req(f"{base}/api/rag/query?q={urllib.parse.quote(q)}")


def rag2_write(p: DistilledPattern, base: str = RAG2) -> Dict[str, Any]:
    entry = {"id": p.id, "domain": DOMAIN, "title": p.title,
             "when_to_use": p.summary, "do_not_use": "; ".join(p.failure_traps)[:500],
             "payload": p.model_dump()}
    return _req(f"{base}/api/rag2/write", entry)


def rag2_get(pattern_id: str, base: str = RAG2) -> DistilledPattern:
    res = _req(f"{base}/api/rag2/search", {"query": pattern_id, "domain": DOMAIN, "limit": 25})
    for r in res.get("results", res.get("docs", [])):
        if r.get("id") == pattern_id:
            payload = r.get("payload", r.get("payload_json"))
            return DistilledPattern.model_validate(json.loads(payload) if isinstance(payload, str) else payload)
    raise KeyError(f"pattern {pattern_id!r} not in RAG 2")
