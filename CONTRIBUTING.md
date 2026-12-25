# Contributing

Thanks for helping. This project plans real people's shifts and real stock
levels, so the bar is about trust: every number must be traceable, testable
and free of anyone's private data.

## The rules

### 1. No company data, ever

- Examples, tests and docs use the synthetic generator (`sca generate`) or a
  public dataset that you download at run time. Never commit the data itself.
- No `.csv`, `.xlsx`, `.parquet`, `.db` or `.sqlite` files outside
  `examples/`, no file over 2 MB, no `.env` file.
- No company, client, site or person names from your own work.

CI enforces this with [`scripts/repo_hygiene.py`](scripts/repo_hygiene.py).
The list of blocked names is private: maintainers keep it in the
`SCA_BLOCKED_TERMS` repository secret, and you can keep your own in a local
`.blocked-terms` file (one term per line; it is git-ignored). Run the check
before you push:

```bash
python3 scripts/repo_hygiene.py
```

### 2. Code makes the numbers, models explain them

Headcounts, standards, forecasts, reorder points and costs come from
deterministic code you can read and test. An assistant connected through MCP
may explain a number, challenge it or escalate it, but never produce one.
If you add an MCP tool, it returns computed values and says where they came
from.

### 3. Prove it offline

- Add `pytest` tests that run without network access or API keys.
- If you change an engine, run the demo backtest before and after and put
  both results in the pull request. A change that makes the backtest worse
  needs a reason.
- Keep runs bounded: solver time limits, row limits, no unbounded loops.

### 4. Keep it one install

- Dependencies go in `pyproject.toml`. Prefer the standard library and the
  existing stack (numpy, pandas, OR-Tools, mcp) before adding a package.
- If you ever add a language model call, read the model name from an
  environment variable with a current default. Hard-coded model names break
  when vendors retire them.

## Set up

```bash
git clone https://github.com/vk2420/Supply-chain-system && cd Supply-chain-system
uv venv && uv pip install -e ".[dev]"
pytest
python3 scripts/repo_hygiene.py
```

## Adding a domain pack

Open a "New domain pack proposal" issue first. It asks which decision the
pack helps with, the data it needs, the method and how you will test it
offline. Then follow [docs/domain-packs.md](docs/domain-packs.md):

1. Put the maths in its own module, with no MCP or CLI code in it.
2. Describe input files with `core.Schema` so imports get the same
   validation report as the labour pack.
3. Expose tools through a `Pack` and register it under the
   `supply_chain_agents.packs` entry point.
4. Add a synthetic or public-data backtest that compares the pack with the
   simple rule people use today.
5. Add the pack to the table in the README.

## Pull requests

Fill in the pull request template: what changed, the commands you ran, and
the effect on backtest results. Small pull requests get reviewed faster.
