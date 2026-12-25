import threading

import numpy as np
import pandas as pd
import pytest

from supply_chain_agents import calendars, forecast, margin, planner, standards, synthetic, workforce, workspace
from supply_chain_agents.agents import DataAgent, WorkforceAgent


def _site(days=800, start="2023-01-02", holiday_share=0.25, country="JP"):
    """1000 units every weekday, a quarter of that on Japanese public holidays, and nothing named."""
    import holidays
    hol = holidays.country_holidays(country, years=range(2023, 2027))
    d = [x for x in pd.date_range(start, periods=days) if x.day_of_week < 5]
    units = [round(1000 * holiday_share) if x.date() in hol else 1000 for x in d]
    return pd.DataFrame({"date": [x.date().isoformat() for x in d], "department": "A", "sku_class": "s",
                         "inbound_units": units, "outbound_units": units})


def test_public_holidays_explain_quiet_days_and_the_forecast_learns_them():
    v = _site()
    assert len(calendars.quiet_days(v)) >= 10
    cal = calendars.build(v, "JP")
    assert calendars.quiet_days(v, cal) == []
    past = v[v["date"] < "2025-02-11"]                       # National Foundation Day, a Tuesday
    assert forecast.forecast(past, "2025-02-11")["outbound_units"].sum() > 900
    assert forecast.forecast(past, "2025-02-11", calendar=calendars.build(past, "JP"))["outbound_units"].sum() == 250
    assert cal["date"].max() > v["date"].max()               # next year's holidays are there to plan with


def test_calendar_periods_wrap_the_year_and_your_own_rows_win():
    v = _site()
    mine = pd.DataFrame({"date": ["2024-01-02"], "closed": ["yes"], "event": ["stocktake"]})
    cal = calendars.build(v, "JP", ["year_end=12-29:01-03"], month_start=True, existing=mine).set_index("date")
    assert cal.loc["2024-01-02", "event"] == "stocktake" and cal.loc["2024-01-02", "closed"] == "yes"
    assert cal.loc["2024-12-30", "event"] == cal.loc["2025-01-03", "event"] == "year_end"
    assert cal.loc["2024-02-01", "event"] == "month_start" and cal.loc["2024-01-04", "event"] == "month_start"
    assert (pd.to_datetime(cal.index).day_of_week < 5).all()  # weekends the site never works stay unnamed
    assert not cal.index.duplicated().any()
    for bad in ("12-29:01-03", "x=13-01", "x=02-30", "x"):
        with pytest.raises(ValueError, match="MM-DD"):
            calendars.build(v, periods=[bad])
    with pytest.raises(ValueError, match="two-letter"):
        calendars.build(v, "ZZ")


def test_trend_is_followed_only_where_it_has_helped():
    d = pd.date_range("2025-01-06", periods=240)
    noise = [1000 * np.exp(np.random.default_rng(s).normal(0, 0.25, 240)) for s in range(12)]
    growth = 1000 * 1.012 ** np.arange(240)
    is_open = np.ones(240, bool)
    assert np.mean([forecast.trend_trust(x, is_open, 239) for x in noise]) <= 0.5
    assert forecast.trend_trust(growth, is_open, 239) == 1.0
    assert forecast.trend_trust(noise[0][:20], is_open[:20], 19) == 1.0   # too little history to judge
    v = pd.DataFrame({"date": d.strftime("%Y-%m-%d"), "department": "A", "sku_class": "s", "inbound_units": 0,
                      "outbound_units": growth.round()})
    seen, later = v.iloc[:200], v.copy()
    later.loc[200:, "outbound_units"] = 1
    a, b = (forecast.forecast(x, v["date"].iloc[200])["outbound_units"].sum() for x in (seen, later))
    assert a == b                                            # nothing after the planned day is used


def test_same_data_gives_the_same_plan_even_on_a_busy_computer(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path))
    data = synthetic.generate(synthetic.WarehouseConfig())
    std, roster = standards.estimate_standards(data["tasks"]), data["roster"]
    fc = forecast.forecast(data["volumes"], "2026-05-05")
    up = {k: x["uplift"] for k, x in margin.for_day("2026-05-05", std, volumes=data["volumes"]).items()}
    stop = threading.Event()

    def burn():
        while not stop.is_set():
            np.linalg.svd(np.random.default_rng(0).random((200, 200)))

    for make in (workforce.deploy_day, planner.plan_day):
        first = make(fc, std, roster, uplift=up)
        stop.clear()
        load = [threading.Thread(target=burn, daemon=True) for _ in range(4)]
        [t.start() for t in load]
        try:
            again = make(fc, std, roster, uplift=up)
        finally:
            stop.set()
            [t.join() for t in load]
        pd.testing.assert_frame_equal(first["assignments"], again["assignments"])
        pd.testing.assert_frame_equal(first["summary"], again["summary"])


def test_quiet_days_are_reported_and_a_typing_error_does_not_size_the_team(tmp_path, monkeypatch):
    monkeypatch.setenv("SCA_HOME", str(tmp_path))
    synthetic.write(synthetic.generate(synthetic.WarehouseConfig()), workspace.home())
    clean = WorkforceAgent().run(workforce.WorkforcePolicy(), 0)
    v = workspace.load("volumes.csv")
    day = v["date"].unique()[30]
    v.loc[v["date"] == day, "outbound_units"] *= 10
    workspace.save(v, "volumes.csv")
    r = WorkforceAgent().run(workforce.WorkforcePolicy(), 0)
    size = [x.data["options"]["recommended"]["core_headcount"] for x in (clean, r)]
    assert abs(size[0] - size[1]) <= 1 and any(day in w and "left out" in w for w in r.warnings)

    quiet = v["date"].unique()[10:90:9]
    v = synthetic.generate(synthetic.WarehouseConfig())["volumes"]
    v.loc[v["date"].isin(quiet), ["inbound_units", "outbound_units"]] //= 4
    workspace.save(v, "volumes.csv")
    assert any("sca calendar" in w for w in DataAgent().run().warnings)
