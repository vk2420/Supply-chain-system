"""Do minutes by SKU type beat one average for the department? Ask your own task log.

Learns the standards on older days, then predicts the hours each activity worked on the newest days
from the units and tasks that were really done. The volume is given, so what is left is how good the
standard itself is. Five ways of writing it, simplest first:

    one rate          minutes per unit for the activity, the whole site together
    one time per task the average time of a task, whatever its size
    by department     minutes per unit by activity and department
    by SKU class      minutes per unit by activity, department and SKU class (pooled)
    task + units      a fixed time per task plus a time per unit, by the same cells (pooled)
"""

from __future__ import annotations

import pandas as pd

from . import standards, worklog, workspace

METHODS = {"one_rate": "one rate per unit", "per_task": "one time per task",
           "department": "minutes per unit by department",
           "sku_class": "minutes per unit by SKU class", "task_and_units": "by SKU class, time per task + per unit"}


def predict(train: pd.DataFrame, test: pd.DataFrame) -> pd.DataFrame:
    """Minutes for every test task under each method, learned from train only."""
    std = standards.estimate_standards(train)
    n_train, n = worklog.counts(train), worklog.counts(test)
    out = pd.DataFrame(index=test.index)

    def rate(keys):
        g = train.groupby(keys)[["minutes", "units"]].sum()
        r = (g["minutes"] / g["units"]).rename("r").reset_index()
        return test[keys].merge(r, on=keys, how="left")["r"].to_numpy()

    out["one_rate"] = rate(["activity"]) * test["units"]
    out["per_task"] = test["activity"].map(train.groupby("activity")["minutes"].sum() / n_train.groupby(train["activity"]).sum()) * n
    out["department"] = rate(["activity", "department"]) * test["units"]
    s = test[standards.KEYS].merge(std, on=standards.KEYS, how="left")
    out["sku_class"] = s["min_per_unit"].to_numpy() * test["units"]
    out["task_and_units"] = s["min_per_task"].to_numpy() * n + s["min_per_extra_unit"].to_numpy() * test["units"]
    out["department"] = out["department"].fillna(out["one_rate"])
    for c in ("sku_class", "task_and_units"):  # a cell the older days never had
        out[c] = out[c].fillna(out["department"])
    return out


def score(real: pd.Series, predicted: pd.DataFrame, groups: list) -> pd.DataFrame:
    """Error on the hours of each group (an activity on a day, say), not on single tasks."""
    y = real.groupby(groups).sum()
    rows = []
    for m in predicted.columns:
        p = predicted[m].groupby(groups).sum()
        gap = (p - y).abs()
        rows.append({"method": m, "error_pct": round(100 * float(gap.sum() / y.sum()), 1),
                     "within_10_pct": round(100 * float((gap <= 0.1 * y).mean()), 1),
                     "bias_pct": round(100 * float(p.sum() / y.sum() - 1), 1)})
    return pd.DataFrame(rows)


def run(holdout_days: int = 28) -> dict:
    tasks = workspace.load("task_log.csv")
    tasks = tasks[(tasks["units"] > 0) & (tasks["minutes"] > 0)]
    days = sorted(tasks["date"].unique())
    if len(days) < 21:
        raise ValueError(f"the task log has {len(days)} days; testing the standards needs at least 21")
    holdout_days = min(holdout_days, len(days) // 3)
    cut = days[-holdout_days]
    train, test = tasks[tasks["date"] < cut], tasks[tasks["date"] >= cut]
    test = test[test["activity"].isin(train["activity"])].reset_index(drop=True)
    p = predict(train, test)
    by = [test["date"], test["activity"]]
    table = score(test["minutes"], p, by)
    per_activity = []
    for a, ix in test.groupby("activity").groups.items():
        s = score(test.loc[ix, "minutes"], p.loc[ix], [test.loc[ix, "date"]]).set_index("method")["error_pct"]
        per_activity.append({"activity": a, **s.to_dict(), "best": s.idxmin()})
    r = {"learned_until": days[-holdout_days - 1], "tested_from": cut, "tested_to": days[-1],
         "test_days": holdout_days, "test_tasks": int(len(test)), "methods": table.to_dict("records"),
         "by_activity": per_activity}
    r["verdict"] = verdict(table)
    r["report_markdown"] = report(r)
    (workspace.home() / "standards_test.md").write_text(r["report_markdown"])
    return r


def verdict(table: pd.DataFrame) -> str:
    e = table.set_index("method")["error_pct"]
    best = e.idxmin()
    simple = e[["one_rate", "per_task", "department"]].min()
    if simple - e[best] < 1.0:
        return (f"On this data a simple average ({simple}% error) is as good as the detailed standards "
                f"({e[best]}%). Check that sku_class really separates easy items from hard ones.")
    text = f"Detail pays here: {METHODS[best]} misses by {e[best]}%, against {simple}% for the best simple average."
    if e["sku_class"] - e["task_and_units"] >= 1.0:
        text += " Counting tasks matters too, so keep task counts in volumes.csv and in known work."
    return text


def report(r: dict) -> str:
    L = [f"# Standards test, {r['tested_from']} to {r['tested_to']}", "",
         f"Learned from tasks up to {r['learned_until']}, tested on {r['test_tasks']:,} newer tasks. "
         "Hours are compared per activity and day, with the real units given.", "",
         "| how the standard is written | error on hours | activity-days within 10% | bias |", "|---|---:|---:|---:|"]
    L += [f"| {METHODS[m['method']]} | {m['error_pct']}% | {m['within_10_pct']}% | {m['bias_pct']:+}% |" for m in r["methods"]]
    L += ["", r["verdict"], "", "Error by activity:", "",
          "| activity | " + " | ".join(METHODS.values()) + " |", "|---|" + "---:|" * len(METHODS)]
    L += [f"| {a['activity']} | " + " | ".join(f"{a[m]}%" for m in METHODS) + " |" for a in r["by_activity"]]
    return "\n".join(L)
