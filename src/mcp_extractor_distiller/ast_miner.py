"""Deterministic capability mining. Python via ast; JS/MJS via a conservative regex."""
from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path
from typing import List, Optional, Sequence

from .models import Capability

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", ".pytest_cache"}
LESSON_RE = re.compile(r"\b(bug|fixme|hack|gotcha|trap|never|must not|must|always|invariant|careful|warning|crash|regress)",
                       re.I)
JS_FN = re.compile(r"^(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)", re.M)
MAX_BYTES = 512_000
MAX_BODY = 3500


def _arg_text(a: ast.arguments) -> str:
    parts: List[str] = []
    pos = a.posonlyargs + a.args
    defaults = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)
    for arg, d in zip(pos, defaults):
        s = arg.arg + (f": {ast.unparse(arg.annotation)}" if arg.annotation else "")
        parts.append(s + ("=..." if d is not None else ""))
    if a.vararg:
        parts.append("*" + a.vararg.arg)
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        parts.append(arg.arg + ("=..." if d is not None else ""))
    if a.kwarg:
        parts.append("**" + a.kwarg.arg)
    return ", ".join(parts)


def _lessons(src: str, first: int, last: int) -> List[str]:
    out: List[str] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT and first <= tok.start[0] <= last:
                text = tok.string.lstrip("# ").strip()
                if LESSON_RE.search(text):
                    out.append(text[:200])
    except (tokenize.TokenError, IndentationError):
        pass
    return out[:8]


def _guards(node: ast.AST) -> List[str]:
    out: List[str] = []
    for n in ast.walk(node):
        if isinstance(n, ast.Assert):
            out.append("assert " + ast.unparse(n.test)[:120])
        elif isinstance(n, ast.Raise) and n.exc is not None:
            out.append("raise " + ast.unparse(n.exc)[:120])
    return out[:8]


def mine_python(src: str, repo: str, rel: str) -> List[Capability]:
    tree = ast.parse(src)
    caps: List[Capability] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
            sig, kind = f"def {node.name}({_arg_text(node.args)}){ret}", "function"
        elif isinstance(node, ast.ClassDef):
            sig, kind = f"class {node.name}", "class"
        else:
            continue
        end = getattr(node, "end_lineno", node.lineno)
        caps.append(Capability(repo=repo, path=rel, name=node.name, kind=kind, signature=sig,
                               doc=(ast.get_docstring(node) or "")[:400], asserts=_guards(node),
                               lessons=_lessons(src, node.lineno, end),
                               body=(ast.get_source_segment(src, node) or "")[:MAX_BODY]))
    return caps


def mine_js(src: str, repo: str, rel: str) -> List[Capability]:
    return [Capability(repo=repo, path=rel, name=m.group(1), kind="function",
                       signature=f"function {m.group(1)}({' '.join(m.group(2).split())})")
            for m in JS_FN.finditer(src)]


def mine_repo(root: Path, max_files: int = 400, file_filter: Optional[Sequence[str]] = None) -> List[Capability]:
    """file_filter: case-insensitive substrings; only files whose repo-relative path contains one are scanned
    (applied before the max_files cap)."""
    ff = [f.lower() for f in file_filter or [] if f]
    root = Path(root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"repo root not found: {root.name}")
    caps: List[Capability] = []
    seen = 0
    for p in sorted(root.rglob("*")):
        if any(part in SKIP_DIRS for part in p.relative_to(root).parts) or not p.is_file():
            continue
        if p.suffix not in {".py", ".js", ".mjs"} or p.stat().st_size > MAX_BYTES:
            continue
        if ff and not any(f in p.relative_to(root).as_posix().lower() for f in ff):
            continue
        seen += 1
        if seen > max_files:
            break
        rel = p.relative_to(root).as_posix()
        try:
            src = p.read_text(encoding="utf-8")
            caps += mine_python(src, root.name, rel) if p.suffix == ".py" else mine_js(src, root.name, rel)
        except (SyntaxError, UnicodeDecodeError):
            continue  # unparseable legacy file: skip, never guess
    return caps


def verify_capability(root: Path, cap: Capability) -> None:
    """Deterministic check: the file exists and the named symbol still has the claimed signature."""
    p = Path(root) / cap.path
    if not p.exists():
        raise FileNotFoundError(f"path does not exist: {cap.path}")
    src = p.read_text(encoding="utf-8")
    found = mine_python(src, cap.repo, cap.path) if p.suffix == ".py" else mine_js(src, cap.repo, cap.path)
    if not any(c.name == cap.name and c.signature == cap.signature for c in found):
        raise ValueError(f"signature mismatch for {cap.name} in {cap.path}")
