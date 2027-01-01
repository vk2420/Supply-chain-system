"""Run 4: an AI plays days through the MCP server, with no other tool.

    uv run sim-play-ai --run ai-1 practice-001          # try one day first
    uv run sim-play-ai --run ai-1 test-001 test-002 ...

It starts Claude Code (``claude``) once per day in an empty folder, with the six simulator tools and nothing else. That
matters: a session inside this repository could read the code, work out the orders that are coming, and win by cheating.
Each day uses your own Claude plan or API key. Finished days are skipped.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import scenarios
from .tools import run_folder

TOOLS = ["sim_start", "sim_state", "sim_options", "sim_act", "sim_advance", "sim_result"]


def command(config: dict, model: str | None, day: str) -> list[str]:
    cmd = ["claude", "-p", f"Manage the day {day} from sim_start to sim_result. Then say in three sentences what you did and why.",
           "--mcp-config", json.dumps(config), "--strict-mcp-config", "--setting-sources", "", "--tools", "",
           "--allowedTools", ",".join(f"mcp__supply-chain__{t}" for t in TOOLS),
           "--output-format", "json", "--no-session-persistence"]
    return cmd + (["--model", model] if model else [])


def play_day(day: str, run: str, model: str | None, robots: int, people: int, timeout: int = 1800) -> dict:
    folder = run_folder(run).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as empty:
        server = {"command": sys.executable, "args": ["-m", "supply_chain_agents.mcp_server"],
                  "env": {"SCA_HOME": str(Path(empty) / "sca"), "SIM_RUN": run, "SIM_RUNS_DIR": str(folder.parent),
                          "SIM_ROBOTS": str(robots), "SIM_PEOPLE": str(people)}}
        out = subprocess.run(command({"mcpServers": {"supply-chain": server}}, model, day), cwd=empty, env=os.environ,
                             capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    try:
        answer = json.loads(out.stdout)
    except json.JSONDecodeError:
        raise SystemExit(f"claude did not answer: {(out.stderr or out.stdout)[-500:]}") from None
    usage = {"day": day, "models": sorted(answer.get("modelUsage", {})), "cost_usd": answer.get("total_cost_usd"),
             "turns": answer.get("num_turns"), "summary": answer.get("result")}
    with open(folder / "ai_usage.jsonl", "a") as f:
        f.write(json.dumps(usage) + "\n")
    return usage


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("days", nargs="+", help="practice-001, test-001, ...")
    p.add_argument("--run", default="ai-1", help="name of this run; use ai-2 and ai-3 to repeat days")
    p.add_argument("--model", help="default: the one your Claude Code uses")
    p.add_argument("--robots", type=int, default=8)
    p.add_argument("--people", type=int, default=3)
    a = p.parse_args()
    if not shutil.which("claude"):
        raise SystemExit("Claude Code is not installed: https://code.claude.com/docs")
    for day in a.days:
        scenarios.get(day)
        done = run_folder(a.run) / f"{day}.json"
        if done.exists():
            print(f"{day}: already played in {a.run}")
            continue
        u = play_day(day, a.run, a.model, a.robots, a.people)
        if not done.exists():
            raise SystemExit(f"{day}: the AI stopped before the end of the day. It said: {u['summary']}")
        r = json.loads(done.read_text())["result"]
        print(f"{day}: {r['orders_on_time']} of {r['orders_arrived']} orders on time, {r['actions']} actions, "
              f"{u['turns']} turns, AI usage {u['cost_usd']} USD")


if __name__ == "__main__":
    main()
