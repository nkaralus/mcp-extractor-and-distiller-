"""Data contracts shared by every stage."""
from __future__ import annotations

from typing import List, Literal

from pydantic import BaseModel, Field


class Capability(BaseModel):
    """One mined symbol. Facts come from the AST, never from a model."""
    repo: str = Field(description="Repo root name, e.g. 'bedrock-forge-mcp'.")
    path: str = Field(description="Path relative to the repo root, forward slashes.")
    name: str = Field(description="Function or class name.")
    kind: Literal["function", "class"] = "function"
    signature: str = Field(description="Normalized signature, e.g. 'def f(a: int, b=...) -> str'.")
    doc: str = ""
    asserts: List[str] = Field(default_factory=list, description="assert/raise guards found in the body.")
    lessons: List[str] = Field(default_factory=list, description="Comments that record bugs, traps or rules.")
    body: str = Field(default="", exclude=True, description="Source text for the distiller prompt only; never persisted.")


class DistilledPattern(BaseModel):
    """Clean-room spec. Contains no legacy source text."""
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{2,63}$", description="Stable kebab-case id.")
    title: str
    summary: str
    source_repo: str
    source_files: List[str] = Field(description="Relative paths verified to exist when distilled.")
    signature: str
    invariants: List[str] = Field(min_length=1)
    inputs: List[str] = Field(default_factory=list)
    outputs: List[str] = Field(default_factory=list)
    failure_traps: List[str] = Field(default_factory=list)
    verification_tests: List[str] = Field(min_length=1, description="Plain-language test cases.")
    distiller: Literal["qwen", "heuristic"] = "heuristic"
    status: Literal["under_review", "approved"] = "under_review"
    transplantable: bool = Field(default=True, description="False for trap and reference cards: never transplant.")
    registry_mode: str = ""
