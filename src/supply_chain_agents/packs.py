"""Domain packs: plug-in sets of MCP tools that share the same core.

A pack is a name, a description and a list of plain Python functions. The MCP
server registers every pack it finds:

- built-in packs listed in ``BUILTIN``
- installed packages that declare an entry point in the group
  ``supply_chain_agents.packs`` pointing at a function that returns a ``Pack``

So a future "buying" or "merchandising" pack can live in its own package,
reuse ``supply_chain_agents.core`` for imports and validation, and appear in
the same MCP server once installed. See docs/domain-packs.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib import import_module
from importlib.metadata import entry_points
from typing import Callable

ENTRY_POINT_GROUP = "supply_chain_agents.packs"
BUILTIN = ["supply_chain_agents.labour_pack:pack", "supply_chain_agents.inventory_pack:pack",
           "supply_chain_agents.qcom_pack:pack", "supply_chain_agents.brief_pack:pack",
           "supply_chain_agents.cost_pack:pack"]


@dataclass
class Pack:
    name: str
    description: str
    tools: list[Callable] = field(default_factory=list)
    instructions: str = ""


def _load(target: str) -> Pack:
    mod, _, attr = target.partition(":")
    return getattr(import_module(mod), attr)()


def available() -> list[Pack]:
    packs = [_load(t) for t in BUILTIN]
    seen = {p.name for p in packs}
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        try:
            p = ep.load()()
        except Exception as e:  # a broken third-party pack should not take the server down
            print(f"[supply-chain-agents] skipped pack {ep.name}: {e}")
            continue
        if p.name not in seen:
            packs.append(p)
            seen.add(p.name)
    return packs
