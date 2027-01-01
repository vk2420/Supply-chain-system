# Simulated warehouse: starter kit

Build a simulated warehouse with orders, queues, racks and robots, then let four managers run the same days:

| run | who decides |
|---|---|
| 1. Fixed rules | nobody steps in |
| 2. Trial and error | code that tries settings on practice days and keeps the best |
| 3. Tools on autopilot | code that always takes the option our tools rate highest |
| 4. AI manager | an AI that sees the same options through MCP and chooses |

The AI earns its place only if run 4 beats run 3.

**What is here:** the six MCP tools, the four managers, the comparison, and checks your simulator must pass. It is
connected to [supply-chain-agents](https://github.com/vk2420/Supply-chain-system), so its tools are there too.

**What is not here: the warehouse.** `toy.py` is a small stand-in with two queues and no floor map, so that everything
runs on day one. Your job is to replace it.

## Start

You need [uv](https://docs.astral.sh/uv/), git and [Claude Code](https://code.claude.com/docs). Make an empty repository
of your own, open Claude Code in it, and paste:

> Clone https://github.com/vk2420/Supply-chain-system into a temporary folder and copy everything in its
> starter/warehouse-simulator folder, hidden files included, into the root of this repository. Then read CLAUDE.md, run
> `uv run pytest -q`, `uv run sim-check` and `uv run sim-compare`, and tell me in plain words what works already and what
> I have to build. Commit it as the first commit.

Start a new Claude Code session afterwards, so it loads `CLAUDE.md` and asks to connect the `supply-chain` tools. Say yes.

## One session per step

Paste one of these into a fresh session. Go on only when the step's checks pass.

**Step 1, the warehouse**

> Do step 1 in CLAUDE.md: the small warehouse with fixed rules. Ask me first how the floor should look, whether people
> or machines pack, and how fast robots move. Then build it in small commits and show me the checks at the end.

**Step 2, our tools on autopilot**

> Do step 2 in CLAUDE.md: make the options and their estimates work for my simulator, then play a day by hand through
> the MCP tools and run the comparison on practice days.

**Step 3, the AI manager**

> Do step 3 in CLAUDE.md: play three practice days with the AI manager, show me its decisions and what it used, and
> stop there. I decide whether we play the test days.

**Step 4, trial and error**

> Do step 4 in CLAUDE.md: give trial and error real settings to search over, using practice days only.

**Step 5, layout**

> Do step 5 in CLAUDE.md: let managers move items and racks between days, at a cost.

## Commands

```bash
uv run sim-check                              # does the simulator keep the rules?
uv run sim-compare                            # runs 1 to 3 on 10 practice days
uv run sim-compare --people 0                 # the same, robots only
uv run sim-play-ai --run ai-1 practice-001    # one day with the AI; uses your own Claude plan or API key
uv run sim-compare --n 1 --ai ai-1            # with the AI's saved day
```

## Share it back

Open a [pack proposal](https://github.com/vk2420/Supply-chain-system/issues/new?template=new_pack.yml) early, so we can
help. Your simulator stays in your repository. Once step 1 passes, we list it in ours.

Use made-up or public numbers only. Nothing may come from an employer's warehouse: no layouts, volumes, speeds or names.
