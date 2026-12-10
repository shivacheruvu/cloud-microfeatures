"""Day 65 Databricks: the attribution model follows the documented steps (idle stays out, task-time split, one-cluster
cap, attributed <= billed), the DuckDB chargeback adds up to the bill, and run_databricks reports the cloud cases
(match, empty table, table not readable, compute refused, attributed > billed, wrong team answer) correctly."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-65-team-chargeback-attributed-cost"
spec = importlib.util.spec_from_file_location("attribution65", FEATURE / "attribution.py")
at = importlib.util.module_from_spec(spec)
spec.loader.exec_module(at)


def test_result_json_is_current():
    saved = json.loads((FEATURE / "result.json").read_text())
    s = at.summarise()
    assert {k: saved[k] for k in s} == json.loads(json.dumps(s))


def test_billing_periods_follow_uptime():
    assert [b["usage_quantity"] for b in at.billing_usage()] == [4.0, 4.0, 2.0, 4.0]


def test_attribution_invariants():
    attr = at.attribute()
    for p in attr["periods"]:
        assert p["attributed"] <= p["billed"] + 1e-9
    for sid, team, s, e, _ in at.QUERIES:
        assert attr["active"][sid] <= at.RATE * (e - s) / 60 + 1e-9      # never more than one cluster's usage
    assert "q06" in attr["capped"]                                        # heavy, short query hits the cap
    assert attr["active"]["q03"] > 0 and attr["active"]["q03"] == max(attr["active"].values())


def test_idle_stays_unattributed():
    # one query alone in an hour, nothing capped: it gets exactly the busy share
    p = at.PERIODS[0]
    saved = at.QUERIES, at.PERIODS, at.UPTIME
    try:
        at.QUERIES, at.PERIODS, at.UPTIME = [("x", "finance", p[0], p[0] + 15, 900)], [p], [p]
        assert at.attribute()["active"]["x"] == pytest.approx(at.RATE * 15 / 60)
    finally:
        at.QUERIES, at.PERIODS, at.UPTIME = saved


def test_chargeback_adds_up_to_the_bill():
    s = at.summarise()
    assert s["charged_total_dbus"] == pytest.approx(s["billed_dbus"], abs=1e-3)
    assert s["attributed_dbus"] < s["billed_dbus"]
    assert {t["team"] for t in s["teams"]} == set(at.TEAMS) and sum(t["queries"] for t in s["teams"]) == 12
    ratios = {round(t["charged_dbus"] / t["active_dbus"], 3) for t in s["teams"]}
    assert len(ratios) == 1                                               # idle spread in proportion to active


def test_cloud_sql_uses_real_tables():
    q = at.chargeback_sql("system.billing.usage", "system.billing.attributed_cost", at.SINCE)
    assert "{" not in q and "granular_tags.query_tags['team']" in q and "current_date() - INTERVAL 30 DAYS" in q
    assert "system.billing.attributed_cost" in at.CHECK_SQL


class FakeApi:
    def __init__(self, check=None, teams=None, fail_on=None, fail_msg="", wrong=False):
        self.check = check or [["1", "2.5", "1.0", "6", "0"]]
        self.teams = teams if teams is not None else [["finance", "3", "0.6", "1.5"], ["supply_chain", "3", "0.4", "1.0"]]
        self.fail_on, self.fail_msg, self.wrong, self.sent = fail_on, fail_msg, wrong, []

    def __call__(self, method, path, body=None):
        if path == "/api/2.0/sql/warehouses":
            return {"warehouses": [{"id": "abc", "enable_serverless_compute": True}]}
        text = body["statement"]
        self.sent.append(body)
        if self.fail_on and self.fail_on in text:
            return {"statement_id": "s", "status": {"state": "FAILED", "error": {"message": self.fail_msg}}}
        if "attributed_cost" in text:
            data = self.check if "over_billed" in text else self.teams
        else:
            team = next(t["value"] for t in body["query_tags"] if t["key"] == "team")
            data = [["x"]] if self.wrong else at.TEAM_ANSWERS[team]
        return {"statement_id": "s", "status": {"state": "SUCCEEDED"}, "result": {"data_array": data}}


def test_cloud_match(capsys):
    api = FakeApi()
    assert at.run_databricks(api) == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "finance 3 queries" in out and "abc" not in out
    assert all({"key": "feature", "value": "day65"} in b["query_tags"] for b in api.sent[:3])


def test_cloud_empty_table_is_a_notice(capsys):
    assert at.run_databricks(FakeApi(check=[["0", None, None, None, "0"]], teams=[])) == 0
    assert "no attributed queries" in capsys.readouterr().out


@pytest.mark.parametrize("fail_on,msg,code,level", [
    ("SELECT dept", "The request could not be processed by the warehouse", 0, "::warning"),
    ("over_billed", "[TABLE_OR_VIEW_NOT_FOUND] system.billing.attributed_cost not found", 0, "::warning"),
    ("over_billed", "PERMISSION_DENIED: user lacks SELECT on system.billing.attributed_cost", 0, "::warning"),
    ("over_billed", "DIVIDE_BY_ZERO", 1, "::error"),
])
def test_refusals(capsys, fail_on, msg, code, level):
    assert at.run_databricks(FakeApi(fail_on=fail_on, fail_msg=msg)) == code
    assert level in capsys.readouterr().out


def test_over_billed_fails(capsys):
    assert at.run_databricks(FakeApi(check=[["2", "1.0", "1.5", "4", "1"]])) == 1
    assert "::error" in capsys.readouterr().out


def test_wrong_team_answer_fails(capsys):
    assert at.run_databricks(FakeApi(wrong=True)) == 1
