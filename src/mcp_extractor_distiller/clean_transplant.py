"""Generate a clean-room module from a DistilledPattern. Never copies legacy source."""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Iterable, List

from .models import DistilledPattern

DRIVE_RE = re.compile(r"[A-Za-z]:[\\/]")
LEGACY_RE = re.compile(r"\b(legacy|shim|compat_)\b", re.I)


class TransplantError(RuntimeError):
    pass


def render_module(p: DistilledPattern) -> str:
    sig = p.signature
    if not sig.startswith("def "):
        raise TransplantError("only function patterns can be transplanted")
    # '=...' defaults become None so the stub parses
    sig = sig.replace("=...", "=None")
    name = re.match(r"def (\w+)", sig).group(1)
    doc = ["Clean-room module generated from a distilled pattern.", "", f"Pattern: {p.id}", p.summary, "", "Invariants:"]
    doc += [f"- {i}" for i in p.invariants]
    if p.failure_traps:
        doc += ["", "Failure traps:"] + [f"- {t}" for t in p.failure_traps]
    body = "\n".join(doc).replace('"""', "'''")
    return f'"""{body}\n"""\nfrom __future__ import annotations\n\n\n{sig}:\n' \
           f'    """Implement against the invariants above."""\n    raise NotImplementedError("{name}")\n'


def render_tests(p: DistilledPattern, module: str) -> str:
    cases = "".join(f"\n\ndef test_{i}():\n    # {t}\n    raise NotImplementedError\n"
                    for i, t in enumerate(p.verification_tests))
    return f'"""Verification stubs for {p.id}."""\nimport {module}  # noqa: F401\n{cases}'


def check_clean(text: str, legacy_sources: Iterable[str] = ()) -> None:
    ast.parse(text)
    if DRIVE_RE.search(text):
        raise TransplantError("hardcoded drive letter in output")
    if LEGACY_RE.search(text.split('"""', 2)[-1]):
        raise TransplantError("legacy/shim marker in code")
    for src in legacy_sources:
        for line in src.splitlines():
            s = line.strip()
            if len(s) >= 40 and s in text:
                raise TransplantError("verbatim legacy line found in output")


def resolve_target(target_dir: Path, module: str) -> Path:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", module):
        raise TransplantError("module name must be snake_case")
    base = Path(target_dir).resolve()
    out = (base / f"{module}.py").resolve()
    if base not in out.parents:
        raise TransplantError("target escapes target_dir")
    return out
