"""The download of the UK grid snapshot, against answers in the form that the API documents.

The answers are made from the snapshot in the package, so the download has to give that file again.
Nothing here reaches the network: respx refuses what is not mocked.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import PACKAGE_DATA
from emissiongate.core.grid import parse_snapshot
from emissiongate.tools import grid_uk

SHIPPED = sorted((PACKAGE_DATA / "grid").glob("uk_london_*.json"))[-1]  # the one that runs use
DOC = json.loads(SHIPPED.read_text(encoding="utf-8"))
NOW = datetime.fromisoformat(DOC["retrieved_at"])
REGIONAL = f"{grid_uk.API}/regional"
END = datetime.fromtimestamp(NOW.timestamp() // 1800 * 1800, UTC)  # the last full half hour
START = END - timedelta(days=7)
HISTORY = f"{REGIONAL}/intensity/{START:%Y-%m-%dT%H:%MZ}/{END:%Y-%m-%dT%H:%MZ}/regionid/13"
FORECAST = f"{REGIONAL}/intensity/{END:%Y-%m-%dT%H:%MZ}/fw48h/regionid/13"
REGIONS = {
    "data": [
        {
            "from": f"{END:%Y-%m-%dT%H:%MZ}",
            "to": f"{END + timedelta(minutes=30):%Y-%m-%dT%H:%MZ}",
            "regions": [
                {"regionid": 12, "shortname": "South England", "intensity": {"forecast": 1}},
                {"regionid": 13, "shortname": "London", "intensity": {"forecast": 2}},
            ],
        }
    ]
}


# A region id that no whole number can be made of, for each of the three answers.
ODD_ID = (
    '{"data": [{"regionid": Infinity, "data": [], '
    '"regions": [{"shortname": "London", "regionid": Infinity}]}]}'
)


def _rows(slots: list[dict]) -> list[dict]:
    rows = []
    for slot in slots:
        start = datetime.fromisoformat(slot["from"])
        rows.append(
            {
                "from": f"{start:%Y-%m-%dT%H:%MZ}",
                "to": f"{start + timedelta(minutes=30):%Y-%m-%dT%H:%MZ}",
                "intensity": {"forecast": slot["g_per_kwh"], "index": "moderate"},
            }
        )
    return rows


def _answer(rows: list[dict], regionid: int = 13, as_list: bool = False) -> dict:
    region = {"regionid": regionid, "shortname": "London", "data": rows}
    return {"data": [region] if as_list else region}


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(grid_uk.time, "sleep", waited.append)
    return waited


@pytest.fixture
def api():
    """The three requests of a snapshot. A test replaces the one that it is about."""
    with respx.mock(assert_all_called=False) as router:
        router.get(REGIONAL, name="regions").respond(json=REGIONS)
        router.get(HISTORY, name="history").respond(json=_answer(_rows(DOC["history"])))
        router.get(FORECAST, name="forecast").respond(json=_answer(_rows(DOC["forecast"])))
        yield router


@pytest.mark.parametrize("as_list", [True, False])  # documented as a list
def test_the_download_gives_the_snapshot_in_the_package(api, as_list: bool) -> None:
    api["history"].respond(json=_answer(_rows(DOC["history"]), as_list=as_list))
    api["forecast"].respond(json=_answer(_rows(DOC["forecast"]), as_list=as_list))
    assert grid_uk.snapshot(NOW) == DOC
    assert [c.request.method for c in api.calls] == ["GET"] * 3


def test_a_time_in_another_zone_asks_for_the_same_hours(api) -> None:
    doc = grid_uk.snapshot(NOW.astimezone(timezone(timedelta(hours=5, minutes=30))))
    assert doc == DOC


def test_hours_that_come_twice_or_after_the_end_are_left_out(api) -> None:
    rows = _rows(DOC["history"])
    late = _rows([{"from": END.isoformat(), "g_per_kwh": 999.0}])
    api["history"].respond(json=_answer([*rows, rows[-1], *late]))
    assert grid_uk.snapshot(NOW)["history"] == DOC["history"]


@pytest.mark.parametrize("missing", ["left out", "null", "no value"])
def test_a_week_with_a_gap_is_not_a_week(api, missing: str) -> None:
    """Its mean is published as that of seven days."""
    rows = _rows(DOC["history"])
    if missing == "left out":
        del rows[100]
    elif missing == "null":
        rows[100]["intensity"]["forecast"] = None
    else:
        del rows[100]["intensity"]["forecast"]
    api["history"].respond(json=_answer(rows))
    gap = re.escape(DOC["history"][100]["from"])
    with pytest.raises(grid_uk.GridApiError, match=rf"1 of 336 half hours, the first at {gap}"):
        grid_uk.snapshot(NOW)


@pytest.mark.parametrize("value", ["-1", "NaN", "Infinity", "true", '"230"', "[230]", "9" * 400])
@pytest.mark.parametrize("which", ["history", "forecast"])
def test_a_value_that_cannot_be_an_intensity_stops_it(api, which: str, value: str) -> None:
    rows = _rows(DOC[which])
    rows[5]["intensity"]["forecast"] = "HERE"
    text = json.dumps(_answer(rows)).replace('"HERE"', value)
    api[which].respond(text=text)
    with pytest.raises(grid_uk.GridApiError, match="not an intensity at"):
        grid_uk.snapshot(NOW)


@pytest.mark.parametrize("which", ["history", "forecast"])
@pytest.mark.parametrize("first", [True, False])
def test_two_values_for_one_half_hour_stop_it(api, which: str, first: bool) -> None:
    """Whichever were taken, it would be in the mean."""
    rows = _rows(DOC[which])
    other = _rows([{**DOC[which][50], "g_per_kwh": 5000.0}])
    api[which].respond(json=_answer([*other, *rows] if first else [*rows, *other]))
    with pytest.raises(grid_uk.GridApiError, match="two values"):
        grid_uk.snapshot(NOW)


@pytest.mark.parametrize("which", ["history", "forecast"])
def test_a_time_between_the_half_hours_stops_it(api, which: str) -> None:
    """It would count in the mean, and push a real half hour out of the last seven days."""
    start = datetime.fromisoformat(DOC[which][50]["from"]) + timedelta(minutes=7)
    odd = _rows([{"from": start.isoformat(), "g_per_kwh": 5000.0}])
    api[which].respond(json=_answer([*_rows(DOC[which]), *odd]))
    with pytest.raises(grid_uk.GridApiError, match="half hour"):
        grid_uk.snapshot(NOW)


def test_a_forecast_may_have_gaps(api) -> None:
    """No figure is worked out from it, so it does not keep a good week from being saved."""
    rows = _rows(DOC["forecast"])
    rows[3]["intensity"]["forecast"] = None
    api["forecast"].respond(json=_answer(rows))
    doc = grid_uk.snapshot(NOW)
    assert doc["history"] == DOC["history"]
    assert doc["forecast"] == [f for i, f in enumerate(DOC["forecast"]) if i != 3]


def test_figures_of_another_region_are_not_londons(api) -> None:
    api["history"].respond(json=_answer(_rows(DOC["history"]), regionid=12))
    with pytest.raises(grid_uk.GridApiError, match="region 12"):
        grid_uk.snapshot(NOW)


def test_london_has_to_be_in_the_list(api) -> None:
    api["regions"].respond(json={"data": [{"regions": REGIONS["data"][0]["regions"][:1]}]})
    with pytest.raises(grid_uk.GridApiError, match="'London' not found"):
        grid_uk.snapshot(NOW)


@pytest.mark.parametrize("which", ["regions", "history", "forecast"])
@pytest.mark.parametrize(
    "body", ["{}", "[]", '{"data": []}', '{"data": null}', '{"data": [1]}', ODD_ID]
)
def test_an_answer_of_another_form_says_so(api, which: str, body: str) -> None:
    api[which].respond(text=body)
    with pytest.raises(grid_uk.GridApiError, match="form"):
        grid_uk.snapshot(NOW)


def test_it_asks_again_twice_and_then_goes_on(api, waits: list[float]) -> None:
    api["history"].side_effect = [
        httpx.Response(500),
        httpx.ConnectTimeout("slow"),
        httpx.Response(200, json=_answer(_rows(DOC["history"]))),
    ]
    assert grid_uk.snapshot(NOW) == DOC
    assert waits == [1.0, 2.0]


@pytest.mark.parametrize(
    "answer", [{"status_code": 503}, {"status_code": 302}, {"text": "<html>busy</html>"}]
)
def test_it_gives_up_after_three_times(api, waits: list[float], answer: dict) -> None:
    route = api["regions"].respond(**answer)
    with pytest.raises(grid_uk.GridApiError, match="GET /regional failed"):
        grid_uk.snapshot(NOW)
    assert route.call_count == 3
    assert waits == [1.0, 2.0]  # none after the last


def test_a_client_that_was_given_stays_open(api) -> None:
    with httpx.Client() as client:
        grid_uk.snapshot(NOW, client)
        assert not client.is_closed


def test_the_command_writes_what_a_run_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(grid_uk, "snapshot", lambda now: DOC)
    out = tmp_path / "grid"
    result = CliRunner().invoke(app, ["grid-snapshot", "--out", str(out)])
    assert result.exit_code == 0, result.output
    (path,) = out.iterdir()
    assert path.name == f"uk_london_{datetime.now(UTC).date().isoformat()}.json"
    assert path.read_bytes() == SHIPPED.read_bytes().replace(b"\r\n", b"\n")
    assert parse_snapshot(json.loads(path.read_text(encoding="utf-8"))).region == "eu-west-2"
    assert "National Energy System Operator" in result.output


def test_a_download_that_fails_writes_nothing_and_says_why(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def broken(now: datetime) -> dict:
        raise grid_uk.GridApiError("GET /regional failed: 503")

    monkeypatch.setattr(grid_uk, "snapshot", broken)
    out = tmp_path / "grid"
    result = CliRunner().invoke(app, ["grid-snapshot", "--out", str(out)])
    assert result.exit_code == 2
    assert "GET /regional failed: 503" in result.output
    assert "Traceback" not in result.output
    assert not out.exists()


def test_only_london_has_a_source(tmp_path: Path) -> None:
    out = tmp_path / "grid"
    result = CliRunner().invoke(app, ["grid-snapshot", "--region", "eu-west-1", "--out", str(out)])
    assert result.exit_code == 2 and not out.exists()
