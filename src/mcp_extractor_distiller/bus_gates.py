"""Telemetry bus core: MuleValidator -> GI_1..GI_3 -> Handler -> Verify -> Commit/Rollback.

Nodes live on 10.2.2.0/24 with CamelCase names. Task frames are single-line ASCII JSON.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Sequence

from mule import MuleValidator
from subnetbus import Action, PathGuard, PathError, Registry, check_all

SUBNET = "10.2.2.0/24"
NODES = ("%LegacySource", "%QwenDistiller", "%RagTopology", "%CleanTarget")
EXCLUDE = ("untyped_variables", "relative_paths_up_tree", "cross_subnet_queries", "freeform_code_blocks",
           "synthetic_transactions")
FRAME_RE = re.compile(r"0x[0-9a-fA-F]{4}")
_OP_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")


class BusRejected(RuntimeError):
    """A gate, the validator, verify, or the handler refused. Nothing was committed."""

    def __init__(self, stage: str, detail: str):
        super().__init__(f"{stage}: {detail}")
        self.stage, self.detail = stage, detail


def make_registry() -> Registry:
    reg = Registry()
    reg.add_subnet(SUBNET, label="extractor-distiller")
    for name in NODES:
        reg.allocate(name, SUBNET, kind="scene_node")
    return reg


@dataclass
class Frame:
    raw: str
    block: Dict[str, Any]


class Bus:
    def __init__(self) -> None:
        self.registry = make_registry()
        self.validator = MuleValidator()
        self._counter = 0x1000

    def frame(self, op: str, target: str, time_slot: str = "SLOT_3_EXECUTE") -> Frame:
        if not _OP_RE.fullmatch(op):
            raise BusRejected("FRAME", f"bad op {op!r}")
        node = self.registry.get(target)
        if node is None:
            raise BusRejected("FRAME", f"unknown node {target!r}")
        self._counter += 1
        block = {"frame_id": f"0x{self._counter & 0xFFFF:04x}", "time_slot": time_slot, "subnet": SUBNET,
                 "op": op, "target": target, "ref": node.ip,
                 "exclude": list(EXCLUDE)}
        raw = json.dumps(block, separators=(",", ":"), ensure_ascii=True)
        ok, parsed, errs = self.validator.validate_raw(raw)
        if not ok:
            raise BusRejected("MULE", "; ".join(errs))
        return Frame(raw, parsed)

    def run(self, frame: Frame, *, paths: Sequence[str] = (), fs_op: Optional[str] = None, fs_root=None,
            handler: Callable[[], Any], verify: Callable[[Any], None],
            commit: Callable[[Any], Any], rollback: Callable[[], None] = lambda: None) -> Any:
        """Validate -> gates -> handler -> verify -> commit. Any failure rolls back and raises BusRejected."""
        ok, _, errs = self.validator.validate_raw(frame.raw)
        if not ok:
            raise BusRejected("MULE", "; ".join(errs))
        guard = None
        if paths:
            if fs_root is None:
                raise BusRejected("GI_3", "paths need an fs_root")
            try:
                guard = PathGuard(fs_root)
            except PathError as e:
                raise BusRejected("GI_3", f"{e.code} {e.detail}") from e
        verdict = check_all(self.registry, frame.block, Action(paths=tuple(paths), fs_op=fs_op), fs_guard=guard)
        if not verdict.ok:
            bad = verdict.failed
            raise BusRejected(bad.gate, f"{bad.code} {bad.detail}")
        try:
            result = handler()
            verify(result)
            if not verdict.still_valid(self.registry):
                raise BusRejected("TOCTOU", "registry changed during handler")
            return commit(result)
        except BaseException:
            rollback()
            raise
