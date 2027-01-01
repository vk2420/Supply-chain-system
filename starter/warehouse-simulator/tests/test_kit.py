import copy
import os
import sys

import numpy as np
import pytest

from warehouse_sim import Simulator, compare, contract, managers, play_ai, scenarios, tools
from warehouse_sim.toy import ToyWarehouse


@pytest.fixture(autouse=True)
def own_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("SIM_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("SIM_RUN", "t")
    tools._day.clear()


@pytest.mark.parametrize("people", [3, 0])
def test_the_simulator_passes_every_check(people):
    assert [r for r in contract.check(Simulator, people=people) if not r["ok"]] == []


def failed(make):
    return {r["check"] for r in contract.check(make) if not r["ok"]}


def test_the_checks_catch_a_simulator_that_cheats():
    class ShowsFuture(ToyWarehouse):
        def state(self):
            return super().state() | {"orders_today": len(self.orders)}

    class LosesOrders(ToyWarehouse):
        def result(self):
            r = super().result()
            return r | {"orders_unfinished": r["orders_unfinished"] + 1}

    class Lucky(ToyWarehouse):
        def result(self):
            return super().result() | {"cost_total": float(np.random.default_rng().random())}

    class SaysYes(ToyWarehouse):
        def act(self, action):
            return super().act(action) | {"applied": True}

    class IgnoresTheTwin(ToyWarehouse):
        def reset(self, s):
            super().reset(scenarios.Scenario(s.name, s.seed, s.robots, s.people))

    assert "the future is hidden" in failed(ShowsFuture)
    assert "no order is lost or counted twice" in failed(LosesOrders)
    assert "the same day twice gives the same result" in failed(Lucky)
    assert "a wrong action is refused and changes nothing" in failed(SaysYes)
    assert "the future is hidden" in failed(IgnoresTheTwin)


def test_textbook_queue():
    assert contract.mmc_wait(0.5, 1.0, 1) == pytest.approx(1.0)             # one server, half busy
    assert contract.mmc_wait(1.5, 1.0, 2) == pytest.approx(9 / 7)           # 0.75^2 / (1 - 0.75^2)
    with pytest.raises(ValueError):
        contract.mmc_wait(2.0, 1.0, 2)


def test_a_day_through_the_tools_equals_a_day_in_code():
    """An AI that always takes the autopilot's option must score exactly what the autopilot scores."""
    state, over = tools.sim_start("practice-004")["state"], False
    assert "seed" not in str(state)
    while not over:
        for _ in range(tools.MAX_ACTIONS):
            pick = managers.autopilot(tools.sim_state(), tools.sim_options()["options"])
            if pick is None:
                break
            assert tools.sim_act(pick, "best estimate")["applied"]
        over = tools.sim_advance()["day_over"]
    assert tools.sim_result() == contract.play(Simulator(), scenarios.get("practice-004"), managers.autopilot)


def test_the_tools_keep_to_the_rules():
    with pytest.raises(ValueError, match="sim_start"):
        tools.sim_state()
    tools.sim_start("test-001")
    with pytest.raises(ValueError, match="already started"):
        tools.sim_start("test-001")
    with pytest.raises(ValueError, match="not over"):
        tools.sim_result()
    with pytest.raises(ValueError, match="multiple"):
        tools.sim_advance(5)
    assert not tools.sim_act("nonsense", "try")["applied"]
    for _ in range(tools.MAX_ACTIONS):
        assert tools.sim_act(tools.sim_options()["options"][0]["id"], "try")["applied"]
    assert "no actions left" in tools.sim_act(tools.sim_options()["options"][0]["id"], "try")["reason"]


def test_the_server_offers_the_simulator_next_to_our_tools():
    from supply_chain_agents.packs import available
    names = {p.name: p for p in available()}
    assert len(names["warehouse-sim"].tools) == 6 and "warehouse-labour" in names


def test_comparison_and_its_verdict():
    assert compare.gap([0.9, 0.8, 0.95], [0.8, 0.7, 0.85])["verdict"] == "better"
    assert compare.gap([0.9, 0.7], [0.8, 0.8])["verdict"] == "no clear difference"
    names = scenarios.days("practice", 3)
    r = compare.run(names, tries=2)
    assert r["rows"]["1 fixed rules"]["actions"] == 0 and "stand-in" in compare.report(r)
    assert not set(compare.TUNING_DAYS) & set(scenarios.days("practice", 100))


def test_a_copy_of_a_running_day_is_independent():
    """options() may want to look ahead by running a copy; that must not touch the real day."""
    s = Simulator()
    s.reset(scenarios.get("practice-001"))
    s.advance(120)
    before = s.state()
    copy.deepcopy(s).advance(120)
    assert s.state() == before


FAKE_CLAUDE = '''#!{python}
"""Stands in for Claude Code: opens the MCP server it is given and plays the day, always taking the best estimate."""
import asyncio, json, os, sys
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

args = sys.argv[1:]
assert args[args.index("--tools") + 1] == "" and "--strict-mcp-config" in args and os.listdir(".") == []
server = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]["supply-chain"]
allowed = args[args.index("--allowedTools") + 1].split(",")
day = args[1].split()[3]

async def main():
    async with stdio_client(StdioServerParameters(**server)) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        async def call(name, **kw):
            assert "mcp__supply-chain__" + name in allowed
            return json.loads((await s.call_tool(name, kw)).content[0].text)
        await call("sim_start", day=day)
        over = False
        while not over:
            best = max((await call("sim_options"))["options"], key=lambda o: o["orders_gained_estimate"])
            if best["orders_gained_estimate"] >= 1:
                await call("sim_act", option_id=best["id"], reason="best estimate")
            over = (await call("sim_advance"))["day_over"]
        await call("sim_result")

asyncio.run(main())
print(json.dumps({{"result": "played", "total_cost_usd": 0.0, "num_turns": 1, "modelUsage": {{}}}}))
'''


def test_the_ai_run_from_launch_to_score_table(tmp_path, monkeypatch, capsys):
    """Everything about run 4 except the model: launch, empty folder, server, tools, saved day, comparison."""
    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    fake.write_text(FAKE_CLAUDE.format(python=sys.executable))
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(sys, "argv", ["sim-play-ai", "--run", "ai-1", "practice-001", "practice-002"])
    play_ai.main()
    assert capsys.readouterr().out.count("orders on time") == 2
    r = compare.run(scenarios.days("practice", 2), ai=["ai-1"], tries=1)
    assert "4 AI manager against 3 tools on autopilot" in compare.report(r)
    with pytest.raises(SystemExit, match="no finished practice-003"):
        compare.run(scenarios.days("practice", 3), ai=["ai-1"], tries=1)
