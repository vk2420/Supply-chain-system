import numpy as np
import pandas as pd
import pytest

from supply_chain_agents import brief, forecast, margin, synthetic, workspace
from supply_chain_agents.agents import Coordinator, DataAgent


def _volumes(days=140, skip_dow=(6,), start="2026-01-05"):
    """100 units a day out, on every weekday not in skip_dow."""
    d = [x for x in pd.date_range(start, periods=days) if x.day_of_week not in skip_dow]
    return pd.DataFrame({"date": [x.date().isoformat() for x in d], "department": "A", "sku_class": "s",
                         "inbound_units": 100, "outbound_units": 100})


def _next(v, dow):
    d = pd.Timestamp(v["date"].max()) + pd.Timedelta(days=1)
    while d.day_of_week != dow:
        d += pd.Timedelta(days=1)
    return d.date().isoformat()


def test_a_weekday_that_never_works_is_closed_until_the_calendar_says_open():
    v = _volumes()
    sunday = _next(v, 6)
    fc = forecast.forecast(v, sunday)
    assert fc.attrs["closed"] and fc["outbound_units"].sum() == 0 and "0 of the last" in fc.attrs["notes"][0]
    cal = pd.DataFrame({"date": [sunday], "closed": ["no"]})
    assert forecast.forecast(v, sunday, calendar=cal)["outbound_units"].sum() == 100
    monday = _next(v, 0)
    assert forecast.forecast(v, monday)["outbound_units"].sum() == 100
    assert forecast.forecast(v, monday, calendar=pd.DataFrame({"date": [monday], "closed": ["yes"]})).attrs["closed"]


def test_days_without_orders_count_as_zero():
    v = _volumes(skip_dow=())
    rare = v.iloc[::14].assign(sku_class="rare", inbound_units=0, outbound_units=50)  # every other Monday
    monday = _next(v, 0)
    fc = forecast.forecast(pd.concat([v, rare]), monday).set_index("sku_class")["outbound_units"]
    assert 20 <= fc["rare"] <= 32 and fc["s"] == 100


def test_promotion_factor_is_learned_from_the_past_only():
    v = _volumes(skip_dow=())
    promo = [d for i, d in enumerate(v["date"]) if (i // 7) % 3 == 2]
    v["outbound_units"] = np.where(v["date"].isin(promo), 150, 100)
    target = (pd.Timestamp(v["date"].max()) + pd.Timedelta(days=1)).date().isoformat()
    cal = pd.DataFrame({"date": promo + [target], "event": "Promo"})
    assert forecast.forecast(v, target, calendar=cal)["outbound_units"].sum() == 150
    assert forecast.forecast(v, target, calendar=cal[cal["date"] != target])["outbound_units"].sum() == 100
    later = v.copy()
    later.loc[later["date"] >= "2026-05-01", "outbound_units"] = 9000
    early = "2026-04-30"
    a, b = forecast.forecast(v, early, calendar=cal), forecast.forecast(later, early, calendar=cal)
    pd.testing.assert_frame_equal(a, b)


def test_new_event_is_planned_as_ordinary_and_says_so():
    v = _volumes(skip_dow=())
    target = _next(v, 2)
    fc = forecast.forecast(v, target, calendar=pd.DataFrame({"date": [target], "event": ["eid"]}))
    assert fc["outbound_units"].sum() == 100 and any("no past 'eid'" in n for n in fc.attrs["notes"])


@pytest.mark.parametrize("times", [10, 0.05])
def test_typing_error_is_left_out_and_reported_unless_confirmed(times):
    v = _volumes(skip_dow=())
    v["outbound_units"] = v["outbound_units"].astype(float)
    day = v["date"].iloc[-7]
    v.loc[v["date"] == day, "outbound_units"] *= times
    target = _next(v, pd.Timestamp(day).day_of_week)
    h = forecast.History(v)
    assert [s["date"] for s in h.suspects()] == [day]
    assert forecast.forecast(h, target)["outbound_units"].sum() == 100
    real = pd.DataFrame({"date": [day], "closed": ["no"]})
    assert not forecast.History(v, real).suspects()
    assert forecast.forecast(v, target, calendar=real)["outbound_units"].sum() != 100


def test_bad_calendar_is_refused():
    v = _volumes()
    for cal in ({"date": ["soon"]}, {"date": ["2026-03-01"], "closed": ["maybe"]}, {"date": ["2026-03-01"] * 2}):
        with pytest.raises(ValueError):
            forecast.forecast(v, "2026-05-01", calendar=pd.DataFrame(cal))


def test_daily_cycle_on_a_closed_day_and_with_a_typo(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path))
    synthetic.write(synthetic.generate(synthetic.WarehouseConfig(days=100, seed=4)), tmp_path)
    vol = workspace.load("volumes.csv")
    nxt = (pd.Timestamp(vol["date"].max()) + pd.Timedelta(days=1)).date().isoformat()
    clean = Coordinator().run_day(nxt)["results"][-1]["data"]["summary"]
    assert DataAgent().run().summary == "All input files look usable."
    pd.DataFrame({"date": [nxt], "closed": ["yes"]}).to_csv(tmp_path / "calendar.csv", index=False)
    out = Coordinator().run_day(nxt)
    assert sum(s["headcount"] for s in out["results"][-1]["data"]["summary"]) == 0 and "Site closed" in out["report"]
    assert brief.people(nxt)["headcount"] == 0
    (tmp_path / "calendar.csv").unlink()
    vol["outbound_units"] = vol["outbound_units"] * np.where(vol["date"] == sorted(vol["date"].unique())[-7], 10, 1)
    vol.to_csv(tmp_path / "volumes.csv", index=False)
    typo = Coordinator().run_day(nxt)
    assert any("the usual" in w for w in typo["results"][0]["warnings"])
    hours = lambda s: sum(x["workload_hours"] for x in s)  # noqa: E731
    assert hours(typo["results"][-1]["data"]["summary"]) < 1.15 * hours(clean)
    assert margin.forecast_misses(vol, workspace.load("standards.csv"), workspace.activity_flows(),
                                  [sorted(vol["date"].unique())[-7]]).empty


def test_reopening_after_a_shutdown_is_not_taken_for_a_closed_weekday():
    v = _volumes()
    shut = (v["date"] >= "2026-04-06") & (v["date"] <= "2026-05-17")   # six weeks with no work at all
    fc = forecast.forecast(v[~shut & (v["date"] < "2026-05-20")], "2026-05-20")
    assert not fc.attrs["closed"] and fc["outbound_units"].sum() == 100
