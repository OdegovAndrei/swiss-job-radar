"""Declarative board registry loader and circuit-key resolver."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path

from adapters.ats import build_adapter_callable, jsonld_adapter


DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parent.parent / "boards.json"

# Shared multi-tenant ATS providers that support provider-wide quorum circuit breaking.
SHARED_PROVIDERS = frozenset(
    {
        "smartrecruiters",
        "workday",
        "oracle_hcm",
        "successfactors",
        "radancy",
        "phenom",
        "eightfold",
        "greenhouse",
        "workable",
        "jibe",
    }
)


@dataclass(frozen=True)
class BoardSpec:
    key: str
    name: str
    adapter: str
    provider: str
    host: str
    gem: bool = False
    params: dict = field(default_factory=dict)

    def circuit_keys(self) -> list[tuple[str, str]]:
        keys: list[tuple[str, str]] = []
        if self.host:
            keys.append((f"host:{self.host}", "host"))
        if self.provider in SHARED_PROVIDERS:
            keys.append((f"provider:{self.provider}", "provider"))
        return keys


def load_board_specs(path: Path | None = None) -> dict[str, BoardSpec]:
    registry_path = Path(path) if path is not None else DEFAULT_REGISTRY_PATH
    raw = json.loads(registry_path.read_text(encoding="utf-8"))
    specs: dict[str, BoardSpec] = {}
    for item in raw.get("boards", []):
        spec = BoardSpec(
            key=item["key"],
            name=item["name"],
            adapter=item["adapter"],
            provider=item.get("provider", "custom"),
            host=item.get("host", ""),
            gem=bool(item.get("gem", False)),
            params=dict(item.get("params") or {}),
        )
        specs[spec.key] = spec
    return specs


def load_board_registry(path: Path | None = None) -> dict[str, tuple[str, object]]:
    """Return `{key: (display_name, fetch_callable)}` built from boards.json."""
    specs = load_board_specs(path)
    return {key: (spec.name, build_adapter_callable(spec)) for key, spec in specs.items()}


__all__ = [
    "BoardSpec",
    "DEFAULT_REGISTRY_PATH",
    "SHARED_PROVIDERS",
    "build_adapter_callable",
    "jsonld_adapter",
    "load_board_registry",
    "load_board_specs",
]
