# Domain packs

The long-term idea is a family of domain agents for supply chain and retail
(labour planning first; buying, selling, merchandising and others later),
all installed the same way and served from the same MCP server.

## What is shared

| module | what it gives a pack |
|---|---|
| `core.py` | `Schema` / `Field` to describe input files, `apply_mapping` to rename columns and translate codes, `validate` to coerce types and explain dropped rows, `ValidationReport` for import reports |
| `workspace.py` | one local folder for all files (`SCA_HOME`) |
| `packs.py` | the `Pack` type and discovery |
| `mcp_server.py` | registers every pack's tools in one server |

## Writing a pack

A pack is a function returning `Pack(name, description, tools, instructions)`.
Tools are plain typed Python functions with a docstring; the MCP server turns
them into tools. Keep the house rule: tools return numbers computed by code,
and the instructions tell the assistant never to invent them.

```python
# my_buying_pack/__init__.py
from supply_chain_agents.packs import Pack
from supply_chain_agents.core import Schema, Field, validate

def reorder_points(service_level: float = 0.95) -> dict:
    """Reorder point per SKU from demand history and lead times."""
    ...

def pack() -> Pack:
    return Pack(name="buying", description="Reorder points and order proposals",
                tools=[reorder_points],
                instructions="Use reorder_points; never estimate quantities yourself.")
```

Register it in the pack's own `pyproject.toml`:

```toml
[project.entry-points."supply_chain_agents.packs"]
buying = "my_buying_pack:pack"
```

Install it next to this package (`uv tool install git+https://github.com/vk2420/Supply-chain-system --with my-buying-pack`)
and its tools appear in `sca-mcp`. Built-in packs are listed in
`packs.BUILTIN`; the warehouse labour pack is `labour_pack.py`, the inventory
replenishment pack is `inventory_pack.py`, and cost to serve is `cost_pack.py` (questions in `cost_setup.py`, costing in `cost_engine.py`).

A working example of a pack in its own repository is
[Quick-commerce-for-all](https://github.com/vk2420/Quick-commerce-for-all):

```bash
uv tool install git+https://github.com/vk2420/Supply-chain-system --with git+https://github.com/vk2420/Quick-commerce-for-all
```

A kit to copy for a pack that plays a simulated warehouse, with its tools, checks and comparison already working:
[starter/warehouse-simulator](../starter/warehouse-simulator/README.md).
