"""Ephemeral Qwen distiller on 127.0.0.1:8082, GBNF-constrained, verified by deterministic handlers.

Paths come from the environment (no hardcoded drives):
  MED_LLAMA_SERVER  path to llama-server executable
  MED_QWEN_MODEL    path to a Qwen 9B/14B GGUF
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

from .models import Capability, DistilledPattern

HOST, PORT = "127.0.0.1", 8082
Completer = Callable[[str, str], str]  # (prompt, grammar) -> raw text


class DistillError(RuntimeError):
    pass


def pattern_gbnf(allowed_paths: List[str]) -> str:
    """GBNF forcing a one-line JSON whose source_files can only be paths we mined (enum of exact strings)."""
    def lit(s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    paths = " | ".join(lit('"' + p + '"') for p in allowed_paths) or lit('""')
    return (
        'root ::= "{" ws "\\"summary\\":" ws str "," ws "\\"source_file\\":" ws path "," ws '
        '"\\"invariants\\":" ws arr "," ws "\\"inputs\\":" ws arr0 "," ws "\\"outputs\\":" ws arr "," ws "\\"failure_traps\\":" ws arr "," ws "\\"verification_tests\\":" ws arr ws "}"\n'
        f"path ::= {paths}\n"
        'arr0 ::= "[" ws (str ("," ws str)*)? ws "]"\n'
        'arr ::= "[" ws str ("," ws str)* ws "]"\n'
        'str ::= "\\"" [^"\\\\\\n]{1,240} "\\""\n'
        "ws ::= [ ]?\n"
    )


def build_prompt(cap: Capability, notes: Optional[List[str]] = None) -> str:
    parts = ["Distill this function into a clean-room spec. Output one-line JSON only with keys summary, source_file, "
             "invariants, inputs, outputs, failure_traps, verification_tests. Describe behavior in your own words; "
             "do not quote source; do not invent facts beyond the data below.",
             "inputs: one 'name: type' entry per argument. outputs: exact return value or artifact shape. "
             "invariants: rules the code enforces. failure_traps: concrete ways it breaks.",
             f"signature: {cap.signature}", f"doc: {cap.doc}", f"guards: {cap.asserts}", f"lessons: {cap.lessons}",
             f"file: {cap.path}"]
    if cap.body:
        parts.append("source (read it, then describe behavior in your own words):\n" + cap.body)
    if notes:
        parts.append("known failure notes from the archive:\n- " + "\n- ".join(notes[:8]))
    return "\n".join(parts) + "\n"


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", name).lower()).strip("-")
    return ("p-" + s)[:63].rstrip("-") if len(s) < 3 or not s[0].isalpha() else s[:63].rstrip("-")


def heuristic_pattern(cap: Capability) -> DistilledPattern:
    inv = [f"Guard preserved: {g}" for g in cap.asserts] or ["Behavior is deterministic for identical inputs."]
    return DistilledPattern(
        id=_slug(cap.repo + "-" + cap.name), title=cap.name, summary=cap.doc.split("\n")[0] or f"Clean-room rewrite of {cap.name}.",
        source_repo=cap.repo, source_files=[cap.path], signature=cap.signature, invariants=inv,
        failure_traps=list(cap.lessons), verification_tests=[f"{cap.name} satisfies each invariant above."],
        distiller="heuristic")


def distill(cap: Capability, repo_root: Path, complete: Optional[Completer] = None,
            notes: Optional[List[str]] = None) -> DistilledPattern:
    """Qwen path when `complete` is given; heuristic path otherwise. Both pass the same verification."""
    if complete is None:
        pat = heuristic_pattern(cap)
    else:
        raw = complete(build_prompt(cap, notes), pattern_gbnf([cap.path]))
        try:
            d = json.loads(raw)
            pat = DistilledPattern(
                id=_slug(cap.repo + "-" + cap.name), title=cap.name, summary=d["summary"], source_repo=cap.repo,
                source_files=[d["source_file"]], signature=cap.signature, invariants=d["invariants"],
                inputs=d.get("inputs", []), outputs=d.get("outputs", []), failure_traps=d["failure_traps"], verification_tests=d["verification_tests"], distiller="qwen")
        except (ValueError, KeyError) as e:
            raise DistillError(f"model output rejected: {e}") from e
    for f in pat.source_files:
        if not os.path.exists(Path(repo_root) / f):
            raise DistillError(f"path does not exist: {f}")
    from .ast_miner import verify_capability
    try:
        verify_capability(repo_root, cap)
    except (FileNotFoundError, ValueError) as e:
        raise DistillError(str(e)) from e
    return pat


def http_completer(timeout: float = 120.0) -> Completer:
    def complete(prompt: str, grammar: str) -> str:
        body = json.dumps({"prompt": prompt, "grammar": grammar, "n_predict": 1400, "temperature": 0}).encode()
        req = urllib.request.Request(f"http://{HOST}:{PORT}/completion", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())["content"].strip()
    return complete


@contextmanager
def qwen_server(startup_timeout: float = 120.0) -> Iterator[Completer]:
    """Start llama-server on :8082, always terminate it so idle VRAM returns to zero."""
    exe, model = os.environ.get("MED_LLAMA_SERVER"), os.environ.get("MED_QWEN_MODEL")
    if not exe or not model or not os.path.exists(exe) or not os.path.exists(model):
        raise DistillError("set MED_LLAMA_SERVER and MED_QWEN_MODEL to existing files")
    proc = subprocess.Popen([exe, "-m", model, "--host", HOST, "--port", str(PORT), "-ngl", "99", "-c", "8192"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + startup_timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                raise DistillError("llama-server exited during startup")
            try:
                with urllib.request.urlopen(f"http://{HOST}:{PORT}/health", timeout=2):
                    break
            except OSError:
                time.sleep(1)
        else:
            raise DistillError("llama-server did not become healthy")
        yield http_completer()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
