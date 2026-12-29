"""Loads by address, and from the answers of CloudWatch and Prometheus (ADR-0069)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import plandocs as d
import pytest
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.contracts import MetricsIndex
from emissiongate.core import telemetry as t
from emissiongate.tools import metrics

START = datetime(2026, 10, 1, tzinfo=UTC)
GROUP, WEB = "aws_autoscaling_group.web", 'module.a["x/y"].aws_instance.web'


def at(hour: int) -> str:
    return (START + timedelta(hours=hour)).isoformat()


# ---- which file ---------------------------------------------------------------------------------


def test_an_address_is_the_name_of_a_file_on_every_system() -> None:
    name = t.file_name(WEB, "envs/prod")
    assert name == "envs%2Fprod~module.a%5B%22x%2Fy%22%5D.aws_instance.web"
    assert t.file_name("aws_instance.w", "") != t.file_name("w", "aws_instance")
    assert t.file_name("../../etc/passwd") == "..%2F..%2Fetc%2Fpasswd"
    assert t.file_name("aws_instance." + "w" * 240) is None


def test_a_name_is_only_used_where_no_other_resource_can_have_it() -> None:
    by_address = t.Key(GROUP, GROUP)
    assert t.keys(GROUP, "", "web_app", alone=True) == [by_address, t.Key("web-app")]
    assert t.keys(GROUP, "", "", alone=True) == [by_address]
    assert t.keys(GROUP, "prod", "web", alone=False) == [t.Key(f"prod~{GROUP}", GROUP, "prod")]
    assert t.keys(GROUP, "", "web", alone=False) == [by_address]


def test_a_file_by_address_says_whose_it_is(tmp_path: Path) -> None:
    """Windows and macOS give the file of `aws_instance.Web` for `aws_instance.web`."""
    doc = {"synthetic": True, "start": at(0), "running": [1], "cpu": [0.5]}
    (key,) = t.keys(GROUP, "prod", "", alone=False)
    file = tmp_path / f"{key.file}.json"
    for wrong in ({}, {"resource_id": GROUP}, {"resource_id": "aws_x.Web", "project": "prod"}):
        file.write_text(json.dumps(doc | wrong), encoding="utf-8")
        with pytest.raises(metrics.MetricsError, match="does not say"):
            metrics.find(tmp_path, [key])
    file.write_text(json.dumps(doc | {"resource_id": GROUP, "project": "prod"}), encoding="utf-8")
    found, series = metrics.find(tmp_path, [t.Key("absent"), key])
    assert found == key and series and series["running"] == [1]


# ---- CloudWatch ---------------------------------------------------------------------------------


def index(*asked: tuple[str, str, int], hours: int = 4) -> MetricsIndex:
    queries = {
        f"q{n}": {"address": a, "series": s, "instance": i} for n, (a, s, i) in enumerate(asked)
    }
    doc = {"start": at(0), "end": at(hours), "queries": queries}
    return MetricsIndex.model_validate(doc)


def answer(*points: dict[int, float], status: str = "Complete") -> dict:
    rows = [
        {
            "Id": f"q{n}",
            "StatusCode": status,
            "Timestamps": [at(h) for h in p],
            "Values": list(p.values()),
        }
        for n, p in enumerate(points)
    ]
    return {"MetricDataResults": rows}


def doc_of(ix: MetricsIndex, *answers: dict) -> dict | str:
    ((project, address), hourly), *_ = t.cloudwatch(ix, answers).items()
    return t.document(hourly, address, project, synthetic=True)


def test_a_group_says_how_many_ran() -> None:
    """A load that was not measured is unknown, and so is a time before the group said its size."""
    ix = index((GROUP, "cpu", 0), (GROUP, "running", 0))
    got = doc_of(ix, answer({0: 50, 1: 40, 3: 20}, {1: 2.5, 2: 3, 3: 0}))
    assert got == {
        "synthetic": True,
        "resource_id": GROUP,
        "start": "2026-10-01T01:00:00Z",
        "interval_hours": 1,
        "running": [2.5, 3, 0],  # a mean of the hour: rounded, a year has too many or too few
        "cpu": [0.4, None, None],  # with nobody running, a load is of nothing
    }
    got = doc_of(ix, answer({0: 50, 1: 40}, {0: 2}))  # it ends where nobody knows any more
    assert isinstance(got, dict) and (got["running"], got["cpu"]) == ([2], [0.5])
    assert "how busy" in str(doc_of(ix, answer({0: 50}, {})))
    assert "how busy" in str(doc_of(ix, answer({}, {0: 2})))


def test_a_machine_that_sends_nothing_is_off() -> None:
    """Two machines: 40 % and 20 % is 30 % of two, and 20 % alone is 20 % of one."""
    ix = index((WEB, "cpu", 0), (WEB, "cpu", 1), hours=5)
    got = doc_of(ix, answer({1: 40}, {1: 20, 2: 20}))
    assert isinstance(got, dict)
    assert (got["start"], got["running"]) == ("2026-10-01T01:00:00Z", [2, 1, 0, 0])
    assert got["cpu"] == [pytest.approx(0.3), 0.2, None, None]


def test_hours_in_which_none_ran_count() -> None:
    """Without them, one that worked one hour in four would run all the year."""
    ix = index((GROUP, "cpu", 0), (GROUP, "running", 0))
    got = doc_of(ix, answer({2: 50}, {0: 0, 1: 0, 2: 1, 3: 0}))
    assert isinstance(got, dict)
    assert (got["start"], got["running"]) == ("2026-10-01T00:00:00Z", [0, 0, 1, 0])
    assert got["cpu"] == [None, None, 0.5, None]
    got = doc_of(ix, answer({}, {0: 0, 1: 0}))  # it never ran, and that is known
    assert isinstance(got, dict) and (got["running"], got["cpu"]) == ([0, 0], [None, None])
    assert metrics.checked(got, "x") == got
    got = doc_of(ix, answer({1: 50}, {0: 0, 1: 0.4}))  # not none: it ran for 24 minutes
    assert isinstance(got, dict) and (got["running"], got["cpu"]) == ([0, 0.4], [None, 0.5])


def test_the_load_of_some_is_not_the_load_of_all() -> None:
    """Two machines of a group ran, and only one says how busy it was."""
    ix = index((WEB, "cpu", 0), (WEB, "running", 0), (WEB, "cpu", 1), (WEB, "running", 1))
    got = doc_of(ix, answer({0: 40, 1: 40}, {0: 1, 1: 1}, {1: 20}, {0: 1, 1: 1}))
    assert isinstance(got, dict) and got["running"] == [2, 2]
    assert got["cpu"] == [None, pytest.approx(0.3)]


def test_a_class_that_a_bucket_has_no_more_is_history() -> None:
    kinds = ("StandardStorage", "GlacierInstantRetrievalStorage")
    ix = index(*(("aws_s3_bucket.logs", f"stored:{k}", 0) for k in kinds), hours=96)
    got = doc_of(ix, answer({0: 5e12, 24: 5e12}, {48: 5e12, 72: 5e12}))
    assert isinstance(got, dict) and got["stored_gb"] == {"GLACIER_IR": 5000.0}


def test_a_bucket_that_is_empty_now_has_no_size() -> None:
    """S3 sends nothing for it any more. Its size of three weeks ago is no figure of today."""
    ix = index(("aws_s3_bucket.logs", "stored:StandardStorage", 0), hours=35 * 24)
    assert isinstance(doc_of(ix, answer({14 * 24: 5e12})), str)
    late = doc_of(ix, answer({32 * 24: 5e12}))  # it is only late
    assert isinstance(late, dict) and late["stored_gb"] == {"STANDARD": 5000.0}


def test_a_gpu_whose_load_is_not_known_leaves_the_hour_unknown() -> None:
    ix = index((GROUP, "cpu", 0), (GROUP, "running", 0), (GROUP, "gpu", 0))
    got = doc_of(ix, answer({0: 50, 1: 50}, {0: 1, 1: 1}, {1: 75}))
    assert isinstance(got, dict)
    assert (got["cpu"], got["gpu"]) == ([None, 0.5], [None, 0.75])
    assert metrics.checked(got, "x") == got


def test_a_bucket_has_what_it_stored_last() -> None:
    """2 TB in decimal units; the classes of Intelligent-Tiering are one."""
    kinds = ("StandardStorage", "IntelligentTieringFAStorage", "IntelligentTieringIAStorage")
    ix = index(*(("aws_s3_bucket.logs", f"stored:{k}", 0) for k in kinds), hours=48)
    got = doc_of(ix, answer({0: 1e12, 24: 2e12}, {24: 3e9}, {24: 1e9}))
    assert isinstance(got, dict)
    assert got["stored_gb"] == {"INTELLIGENT_TIERING": 4.0, "STANDARD": 2000.0}
    assert got["as_of"] == "2026-10-02T00:00:00Z"
    assert metrics.checked(got, "x") == got


@pytest.mark.parametrize(
    ("answers", "why"),
    [
        ([answer({0: 1}, status="PartialData")], "no complete answer"),
        ([answer({0: 1}, status="Forbidden")], "Forbidden"),
        ([answer({0: 1}, status="InternalError")], "InternalError"),
        ([answer({0: 101})], "a load of 101%"),
        ([answer({0: -1})], "not a measurement"),
        ([answer({0: float("nan")})], "not a measurement"),
        ([answer({0: 1}, {0: 1})], "not to these queries"),
        ([{}], "no MetricDataResults"),
        ([], "no complete answer"),
    ],
)
def test_an_answer_that_does_not_fit_is_refused(answers: list[dict], why: str) -> None:
    with pytest.raises(t.TelemetryError, match=why):
        t.cloudwatch(index((WEB, "cpu", 0)), answers)


def test_an_answer_may_be_on_several_pages() -> None:
    ix = index((WEB, "cpu", 0), hours=2)
    got = doc_of(ix, answer({0: 10}, status="PartialData"), answer({1: 20}))
    assert isinstance(got, dict) and got["cpu"] == [0.1, 0.2]


# ---- Prometheus ---------------------------------------------------------------------------------


def matrix(*rows: tuple[dict, dict[int, float]]) -> dict:
    base = START.timestamp()
    result = [
        {"metric": labels, "values": [[base + h * 3600, str(v)] for h, v in points.items()]}
        for labels, points in rows
    ]
    return {"status": "success", "data": {"resultType": "matrix", "result": result}}


def test_a_count_that_is_always_zero_is_a_wrong_label() -> None:
    """`or vector(0)` gives a 0 for a job that does not exist, too."""
    zeros = ({"address": GROUP, "series": "running"}, {h: 0 for h in range(1, 841)})
    (hourly,) = t.prometheus([matrix(zeros)]).values()
    assert "wrong label" in str(t.document(hourly, GROUP, "", synthetic=True))


def test_prometheus_looks_back() -> None:
    """The value of 02:00 is the mean from 01:00 to 02:00, so it is of the hour from 01:00."""
    rows = [({"address": GROUP, "series": s}, {2: v}) for s, v in (("cpu", 0.5), ("running", 4))]
    ((key, hourly),) = t.prometheus([matrix(*rows)]).items()
    got = t.document(hourly, GROUP, "", synthetic=True)
    assert key == ("", GROUP) and isinstance(got, dict)
    assert (got["start"], got["running"], got["cpu"]) == ("2026-10-01T01:00:00Z", [4], [0.5])


@pytest.mark.parametrize(
    ("doc", "why"),
    [
        ({"status": "error"}, "not the answer"),
        (matrix(({"series": "cpu"}, {1: 0.5})), "needs the labels"),
        (matrix(({"address": GROUP, "series": "disk"}, {1: 0.5})), "needs the labels"),
        (matrix(({"address": GROUP, "series": "cpu"}, {1: 50})), "a load of"),
        (matrix(({"address": GROUP, "series": "cpu"}, {1.5: 0.5})), "start of an hour"),
        (matrix(*[({"address": GROUP, "series": "cpu"}, {1: 0.5})] * 2), "more than one"),
    ],
)
def test_a_series_that_does_not_fit_is_refused(doc: dict, why: str) -> None:
    with pytest.raises(t.TelemetryError, match=why):
        t.prometheus([doc])


def test_one_thing_is_not_measured_twice() -> None:
    a, b = t.Hourly(cpu={START: 0.5}), t.Hourly(cpu={START: 0.4})
    with pytest.raises(t.TelemetryError, match="given twice"):
        a.add(b, GROUP)


# ---- the commands -------------------------------------------------------------------------------


def _run(*args: object) -> tuple[int, str]:
    got = CliRunner().invoke(app, ["metrics", *map(str, args)])
    return got.exit_code, got.output


def _plan(tmp_path: Path) -> Path:
    instance = {"instance_type": "g5.xlarge", "availability_zone": "eu-west-1a"}
    names = [f"module.a.aws_instance.web[{n}]" for n in range(2)]
    group = d.asg() | {"name": "synthetic-web"}
    found = [
        *(d.resource(a, instance | {"id": f"i-synthetic-{n}"}) for n, a in enumerate(names)),
        d.resource(GROUP, group),
        d.resource("aws_launch_template.t", d.template()),
        d.resource("aws_s3_bucket.logs", {"bucket": "synthetic-logs", "region": "eu-west-1"}),
        d.resource(
            "aws_db_instance.db",
            {"instance_class": "db.r5.large", "availability_zone": "eu-west-1a"},
        ),
    ]
    names = [r["address"] for r in found if "module" not in r["address"]]
    configs = [d.config(a) for a in names if a not in (GROUP, "aws_launch_template.t")]
    configs += [d.ASG_CONFIG, d.TEMPLATE_CONFIG]
    doc = d.plan(resources=found, configs=configs)
    changes = [d.change(r["address"], "no-op", r["values"], r["values"]) for r in found]
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(doc | {"resource_changes": changes}), encoding="utf-8")
    return path


def test_from_a_plan_to_the_files(tmp_path: Path) -> None:
    code, said = _run("queries", "--plan-json", _plan(tmp_path), "--out", tmp_path / "q")
    assert code == 0, said
    assert "aws_db_instance.db: the plan does not say its identifier" in said.replace("\n", " ")
    (request,) = (tmp_path / "q" / "requests").iterdir()
    assert request.name == "eu-west-1-1.json"
    asked = json.loads(request.read_text(encoding="utf-8"))
    names = [
        (m["MetricName"], m["Dimensions"][0]["Value"])
        for q in asked["MetricDataQueries"]
        for m in [q["MetricStat"]["Metric"]]
        if m["Namespace"] != "AWS/S3"
    ]
    assert names == [
        ("CPUUtilization", "synthetic-web"),
        ("GroupInServiceInstances", "synthetic-web"),
        ("CPUUtilization", "i-synthetic-0"),
        ("nvidia_smi_utilization_gpu", "i-synthetic-0"),
        ("CPUUtilization", "i-synthetic-1"),
        ("nvidia_smi_utilization_gpu", "i-synthetic-1"),
    ]
    take = ("import", "--cloudwatch", tmp_path / "q", "--data-origin", "synthetic")
    code, said = _run(*take, "--data-dir", tmp_path / "data")
    assert code == 1 and "there is no answer to eu-west-1-1.json" in said

    start = datetime.fromisoformat(asked["StartTime"])
    times = [(start + timedelta(hours=h)).isoformat() for h in range(35 * 24)]
    value = {"CPUUtilization": 20, "GroupInServiceInstances": 6, "BucketSizeBytes": 1e12}
    rows = [
        {
            "Id": q["Id"],
            "StatusCode": "Complete",
            "Timestamps": times,
            "Values": [value.get(q["MetricStat"]["Metric"]["MetricName"], 90)] * len(times),
        }
        for q in asked["MetricDataQueries"]
    ]
    answers = tmp_path / "q" / "answers" / request.name
    answers.write_text(json.dumps({"MetricDataResults": rows}), encoding="utf-8")
    code, said = _run(*take, "--data-dir", tmp_path / "data")
    assert code == 0, said
    folder = tmp_path / "data" / "metrics"
    assert sorted(p.name for p in folder.iterdir()) == [
        "aws_autoscaling_group.web.json",
        "aws_s3_bucket.logs.json",
        "module.a.aws_instance.web.json",
    ]
    (key,) = t.keys("module.a.aws_instance.web", "", "", alone=True)
    _, series = metrics.find(folder, [key])
    assert series and set(series["running"]) == {2} and set(series["gpu"]) == {0.9}


def test_the_answers_of_other_queries_are_not_mixed_in(tmp_path: Path) -> None:
    (tmp_path / "q").mkdir()
    (tmp_path / "q" / "old.json").write_text("{}", encoding="utf-8")
    code, said = _run("queries", "--plan-json", _plan(tmp_path), "--out", tmp_path / "q")
    assert code == 1 and "is not empty" in said.replace("\n", " ")


def test_nothing_is_written_if_one_file_does_not_fit(tmp_path: Path) -> None:
    good = [({"address": GROUP, "series": s}, {1: 0.5}) for s in ("cpu", "running")]
    bad = [
        ({"address": WEB, "series": s}, {1 + n * 1.0: 0.5 for n in range(400 * 24)})
        for s in ("cpu", "running")
    ]
    file = tmp_path / "p.json"
    file.write_text(json.dumps(matrix(*good, *bad)), encoding="utf-8")
    args = ("import", "--prometheus", file, "--data-dir", tmp_path / "d")
    code, said = _run(*args, "--data-origin", "synthetic")
    assert code == 1 and "at most" in said
    assert not (tmp_path / "d" / "metrics").exists() or not list(
        (tmp_path / "d" / "metrics").iterdir()
    )
    assert _run(*args, "--data-origin", "mine")[0] == 2
