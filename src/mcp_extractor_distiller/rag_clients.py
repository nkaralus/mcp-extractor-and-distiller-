"""RAG 1 (read-only GET) and RAG 2 (staging + approved patterns). Endpoints are overridable for tests."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List

from .models import DistilledPattern

RAG1 = os.environ.get("MED_RAG1", "http://127.0.0.1:8765")
RAG2 = os.environ.get("MED_RAG2", "http://127.0.0.1:8768")
STAGING = "review_staging"
APPROVED = "distilled_patterns"


class NotApproved(RuntimeError):
    """Fail-closed: the entry is missing, still under review, or not transplantable."""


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


def rag1_notes(repo: str, base: str = RAG1, limit: int = 8) -> List[str]:
    """Failure notes for a repo as short strings, whatever shape RAG 1 returns them in."""
    res = rag1_query(f"{repo} bug failure lesson trap", base)
    out: List[str] = []
    for item in (res.get("notes") or []) + (res.get("docs") or []):
        if isinstance(item, dict):
            item = next((item[k] for k in ("note", "text", "content", "title") if isinstance(item.get(k), str)),
                        json.dumps(item))
        out.append(str(item).strip()[:240])
    return [o for o in out if o][:limit]


def rag2_write(p: DistilledPattern, domain: str = STAGING, base: str = RAG2, entry_id: str = "") -> Dict[str, Any]:
    entry = {"id": entry_id or p.id, "domain": domain, "title": p.title,
             "when_to_use": p.summary, "do_not_use": "; ".join(p.failure_traps)[:500],
             "payload": p.model_dump()}
    return _req(f"{base}/api/rag2/write", entry)


def rag2_lookup(pattern_id: str, base: str = RAG2) -> Dict[str, Any]:
    """Raw entry (domain + payload) by id across all domains."""
    # A bare id (no 'domain:' prefix) resolves to the approved domain only; review_staging ids need their prefix.
    wanted = [pattern_id] + ([f"{APPROVED}:{pattern_id}"] if ":" not in pattern_id else [])
    for want in wanted:
        res = _req(f"{base}/api/rag2/search", {"query": want, "domain": "", "limit": 25})
        for r in res.get("results", res.get("docs", [])):
            if r.get("id") == want:
                return r
    raise KeyError(f"pattern {pattern_id!r} not in RAG 2")


def _pattern(r: Dict[str, Any]) -> DistilledPattern:
    payload = r.get("payload", r.get("payload_json"))
    return DistilledPattern.model_validate(json.loads(payload) if isinstance(payload, str) else payload)


def rag2_get_approved(pattern_id: str, base: str = RAG2) -> DistilledPattern:
    """Fail-closed: only domain distilled_patterns AND status approved is returned."""
    r = rag2_lookup(pattern_id, base)
    p = _pattern(r)
    if r.get("domain") != APPROVED or p.status != "approved":
        raise NotApproved(f"{pattern_id!r} is in {r.get('domain')!r} with status {p.status!r}; approve it first")
    return p


def rag2_list(domain: str, base: str = RAG2, limit: int = 200) -> List[Dict[str, Any]]:
    return _req(f"{base}/api/rag2/search", {"query": "", "domain": domain, "limit": limit}).get("results", [])


def rag2_write_raw(entry: Dict[str, Any], base: str = RAG2) -> Dict[str, Any]:
    """Write a prebuilt entry (catalog cards)."""
    return _req(f"{base}/api/rag2/write", entry)
