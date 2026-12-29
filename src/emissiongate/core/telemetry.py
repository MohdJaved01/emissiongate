"""Which file has the load of a resource, the CloudWatch queries that fill it, and what is made of
their answers (ADR-0069). Pure: the customer asks CloudWatch or Prometheus, with a role of theirs.

A file has one value for each hour. What was not measured is left out or unknown, never guessed.
"""

from __future__ import annotations

import math
import re
import string
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from emissiongate.contracts import MetricQuery, MetricsIndex

MAX_FILE = 240  # with `.json`, below what file systems take
QUERIES_MAX = 500  # in one GetMetricData request
HOUR, DAY = timedelta(hours=1), timedelta(days=1)
S3_LATE = timedelta(days=3)  # S3 sends the size of a bucket once a day, and some time later
BYTES_PER_GB = 1e9  # decimal, as in METHODOLOGY G4
NAME = re.compile(r"[A-Za-z0-9-]{1,240}")
# S3's StorageType -> the class that its objects are in. What S3 adds to an object is not in it.
STORED = {
    "StandardStorage": "STANDARD",
    "StandardIAStorage": "STANDARD_IA",
    "OneZoneIAStorage": "ONEZONE_IA",
    "ReducedRedundancyStorage": "REDUCED_REDUNDANCY",
    "GlacierInstantRetrievalStorage": "GLACIER_IR",
    "GlacierStorage": "GLACIER",
    "DeepArchiveStorage": "DEEP_ARCHIVE",
    "IntelligentTieringFAStorage": "INTELLIGENT_TIERING",
    "IntelligentTieringIAStorage": "INTELLIGENT_TIERING",
    "IntelligentTieringAIAStorage": "INTELLIGENT_TIERING",
    "IntelligentTieringAAStorage": "INTELLIGENT_TIERING",
    "IntelligentTieringDAAStorage": "INTELLIGENT_TIERING",
}
# By type of resource: (namespace, dimension, the attribute with its value).
LOADS = {
    "aws_autoscaling_group": ("AWS/EC2", "AutoScalingGroupName", "name"),
    "aws_instance": ("AWS/EC2", "InstanceId", "id"),
    "aws_db_instance": ("AWS/RDS", "DBInstanceIdentifier", "identifier"),
    "aws_rds_cluster_instance": ("AWS/RDS", "DBInstanceIdentifier", "identifier"),
}
BUCKET = "aws_s3_bucket"
PLAIN = frozenset(string.ascii_letters + string.digits + "_.-")
SERIES = ("cpu", "gpu", "running", "requests")


class TelemetryError(ValueError):
    """An answer cannot be used."""


# ---- which file ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Key:
    """A file with metrics, without `.json`, and whose it has to say it is."""

    file: str
    address: str = ""  # "": its file has the name only, as in one project's top directory
    project: str = ""


def _quoted(text: str) -> str:
    return "".join(
        c if c in PLAIN else "".join(f"%{b:02X}" for b in c.encode("utf-8", "replace"))
        for c in text
    )


def file_name(address: str, project: str = "") -> str | None:
    """The address as the name of a file: what a file cannot have in its name is `%` and two digits.
    None if that is too long."""
    name = (_quoted(project) + "~" if project else "") + _quoted(address)
    return name if len(name) <= MAX_FILE else None


def keys(address: str, project: str, name: str, alone: bool) -> list[Key]:
    """Where to look, the surest first. `name`: of the resource, if no other one has it. `alone`:
    there is one project, so an address needs no project to be certain."""
    out = [(address, project)] if project else []
    out += [(address, "")] if alone or not project else []
    found = [Key(f, a, p) for a, p in out if (f := file_name(a, p))]
    rid = name.replace("_", "-")
    return found + ([Key(rid)] if alone and NAME.fullmatch(rid) else [])


# ---- the queries --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Wanted:
    """A resource whose metrics are asked for."""

    address: str
    tf_type: str
    region: str
    named: tuple[str, ...]  # what AWS calls each of its instances
    gpu: bool = False


def _query(namespace: str, metric: str, dims: Mapping[str, str], period: int = 3600) -> dict:
    listed = [{"Name": k, "Value": v} for k, v in dims.items()]
    what = {"Namespace": namespace, "MetricName": metric, "Dimensions": listed}
    return {"MetricStat": {"Metric": what, "Period": period, "Stat": "Average"}}


def _asked(w: Wanted, named: str) -> Iterable[tuple[str, dict]]:
    if w.tf_type == BUCKET:
        for kind in STORED:
            dims = {"BucketName": named, "StorageType": kind}
            yield f"stored:{kind}", _query("AWS/S3", "BucketSizeBytes", dims, 86_400)
        return
    namespace, dimension, _ = LOADS[w.tf_type]
    dims = {dimension: named}
    yield "cpu", _query(namespace, "CPUUtilization", dims)
    if w.tf_type == "aws_autoscaling_group":
        yield "running", _query("AWS/AutoScaling", "GroupInServiceInstances", dims)
    if w.gpu:
        yield "gpu", _query("CWAgent", "nvidia_smi_utilization_gpu", dims)


def queries(
    wanted: Iterable[Wanted], project: str, now: datetime, days: int
) -> tuple[dict[str, dict], MetricsIndex]:
    """Requests for GetMetricData by the name of their file, and what each query in them is for."""
    end = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=days)
    by_region: dict[str, list[dict]] = {}
    index: dict[str, MetricQuery] = {}
    for w in sorted(wanted, key=lambda w: (w.region, w.address)):
        for n, named in enumerate(w.named):
            for series, query in _asked(w, named):
                qid = f"q{len(index)}"
                index[qid] = MetricQuery(address=w.address, series=series, instance=n)
                by_region.setdefault(w.region, []).append({"Id": qid, **query})
    window = {"StartTime": _iso(start), "EndTime": _iso(end), "ScanBy": "TimestampAscending"}
    requests = {
        f"{region}-{i // QUERIES_MAX + 1}": {"MetricDataQueries": rows[i : i + QUERIES_MAX]}
        | window
        for region, rows in by_region.items()
        for i in range(0, len(rows), QUERIES_MAX)
    }
    return requests, MetricsIndex(project=project, start=start, end=end, queries=index)


def _iso(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- the answers --------------------------------------------------------------------------------


@dataclass
class Hourly:
    """What was measured of one resource, by the start of the hour."""

    running: dict[datetime, float] = field(default_factory=dict)
    cpu: dict[datetime, float] = field(default_factory=dict)
    gpu: dict[datetime, float] = field(default_factory=dict)
    requests: dict[datetime, float] = field(default_factory=dict)
    stored_gb: dict[str, float] = field(default_factory=dict)
    as_of: datetime | None = None
    counted: bool = True  # False: a 0 in `running` can also mean that nobody counted

    def add(self, other: Hourly, address: str) -> None:
        for name in (*SERIES, "stored_gb"):
            mine, theirs = getattr(self, name), getattr(other, name)
            if mine and theirs:
                raise TelemetryError(f"{address}: its {name} is given twice")
            mine.update(theirs)
        self.as_of = self.as_of or other.as_of
        self.counted = other.counted if other.running else self.counted


def _number(value: Any, what: str) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise TelemetryError(f"{what}: not a number") from None
    if not math.isfinite(x) or x < 0:
        raise TelemetryError(f"{what}: {x} is not a measurement")
    return x


def _share(x: float, what: str) -> float:
    if x > 1.005:  # an average of rounded values can be a little above
        raise TelemetryError(f"{what}: a load of {x:.0%}")
    return min(x, 1.0)


def _time(value: Any, what: str) -> datetime:
    try:
        if isinstance(value, int | float) and not isinstance(value, bool):
            return datetime.fromtimestamp(value, UTC)
        ts = datetime.fromisoformat(value)
    except (TypeError, ValueError, OverflowError, OSError):
        raise TelemetryError(f"{what}: not a time") from None
    if ts.tzinfo is None:
        raise TelemetryError(f"{what}: a time without a time zone")
    return ts.astimezone(UTC)


def _hour(ts: datetime, what: str) -> datetime:
    if ts.minute or ts.second or ts.microsecond:
        raise TelemetryError(f"{what}: {_iso(ts)} is not the start of an hour")
    return ts


def _answers(index: MetricsIndex, answers: Iterable[Any]) -> dict[str, dict[datetime, float]]:
    """The points of every query. One may be on several pages, and only the last is complete."""
    points: dict[str, dict[datetime, float]] = {}
    complete: set[str] = set()
    for doc in answers:
        rows = doc.get("MetricDataResults") if isinstance(doc, dict) else None
        if not isinstance(rows, list):
            raise TelemetryError("an answer has no MetricDataResults")
        for row in rows:
            qid = row.get("Id") if isinstance(row, dict) else None
            if qid not in index.queries:
                raise TelemetryError("an answer is not to these queries")
            what = f"{index.queries[qid].address}: {index.queries[qid].series}"
            if row.get("StatusCode") not in ("Complete", "PartialData"):
                raise TelemetryError(f"{what}: CloudWatch says {str(row.get('StatusCode'))[:40]}")
            complete |= {qid} if row["StatusCode"] == "Complete" else set()
            times, values = row.get("Timestamps"), row.get("Values")
            if not (isinstance(times, list) and isinstance(values, list)):
                raise TelemetryError(f"{what}: it has no points")
            if len(times) != len(values):
                raise TelemetryError(f"{what}: not a value for each time")
            here = points.setdefault(qid, {})
            for t, v in zip(times, values, strict=True):
                here[_time(t, what)] = _number(v, what)
    if missing := sorted(set(index.queries) - complete):
        q = index.queries[missing[0]]
        raise TelemetryError(
            f"{len(missing)} queries have no complete answer, for example {q.address}: {q.series}"
        )
    return points


def cloudwatch(index: MetricsIndex, answers: Iterable[Any]) -> dict[tuple[str, str], Hourly]:
    """What CloudWatch's answers say, by (project, address)."""
    points = _answers(index, answers)
    by_resource: dict[str, dict[int, dict[str, dict[datetime, float]]]] = {}
    for qid, q in index.queries.items():
        by_resource.setdefault(q.address, {}).setdefault(q.instance, {})[q.series] = points[qid]
    return {
        (index.project, address): _together(address, instances, index.end)
        for address, instances in by_resource.items()
    }


def _together(
    address: str, instances: dict[int, dict[str, dict[datetime, float]]], end: datetime
) -> Hourly:
    out = Hourly()
    begins = min((t for p in instances.values() for t in p.get("cpu", {})), default=end)
    known: dict[str, dict[datetime, list[tuple[float, float]]]] = {"cpu": {}, "gpu": {}}
    for parts in instances.values():
        # A class or bucket that is empty now sends nothing more. Its last size is history.
        sizes = [t for name, p in parts.items() if name.startswith("stored:") for t in p]
        newest = max(sizes, default=end)
        for name, points in parts.items():
            if name.startswith("stored:") and points and newest - max(points) <= DAY:
                if end - newest > S3_LATE:
                    continue
                latest = max(points)
                klass = STORED.get(name.removeprefix("stored:"))
                if klass is None:
                    raise TelemetryError(f"{address}: {name[:40]} is not a class of S3")
                out.stored_gb[klass] = out.stored_gb.get(klass, 0) + points[latest] / BYTES_PER_GB
                out.as_of = min(out.as_of or latest, latest)
        cpu = {_hour(t, address): v for t, v in parts.get("cpu", {}).items()}
        ran = parts.get("running")
        if ran is None:  # one machine: it sends nothing while it is off
            hours = max(0, math.ceil((end - begins) / HOUR))
            ran = {t: float(t in cpu) for t in (begins + i * HOUR for i in range(hours))}
        for t, n in ran.items():
            out.running[_hour(t, address)] = out.running.get(t, 0) + n
        for name in known:
            for t, v in parts.get(name, {}).items():
                share = _share(v / 100, f"{address}: {name}")
                known[name].setdefault(t, []).append((share, ran.get(t, 0)))
    if len(instances) > 1 and any("running" in p for p in instances.values()):
        # Several groups are one resource: an hour counts if all of them say how many ran.
        every = [set(p.get("running", {})) for p in instances.values()]
        both = set.intersection(*every)
        out.running = {t: n for t, n in out.running.items() if t in both}
    for name, hours in known.items():
        for t, pairs in hours.items():
            weight = sum(w for _, w in pairs)
            # The load of some of them says nothing about the others.
            if weight and math.isclose(weight, out.running.get(t, weight)):
                getattr(out, name)[t] = sum(v * w for v, w in pairs) / weight
    return out


def prometheus(docs: Iterable[Any]) -> dict[tuple[str, str], Hourly]:
    """The answers of Prometheus to range queries with a step of an hour. Each series has the labels
    `address` and `series`, and `project` if there are several. A value is of the hour before its
    time: Prometheus looks back."""
    out: dict[tuple[str, str], Hourly] = {}
    for doc in docs:
        data = doc.get("data") if isinstance(doc, dict) and doc.get("status") == "success" else None
        if not isinstance(data, dict) or data.get("resultType") != "matrix":
            raise TelemetryError("not the answer to a range query of Prometheus")
        for row in data.get("result") or []:
            labels = row.get("metric") or {}
            address, series = labels.get("address"), labels.get("series")
            if not address or series not in SERIES:
                raise TelemetryError(
                    "a series needs the labels `address`, and `series`: " + ", ".join(SERIES)
                )
            what = f"{address}: {series}"
            of = out.setdefault((labels.get("project", ""), address), Hourly(counted=False))
            target = getattr(of, series)
            if target:
                raise TelemetryError(f"{what}: more than one series has these labels")
            for t, v in row.get("values") or []:
                x = _number(v, what)
                hour = _hour(_time(t, what), what) - HOUR
                target[hour] = _share(x, what) if series in ("cpu", "gpu") else x
    return out


def _count(x: float) -> float:
    """The mean number in an hour: a group that starts one for 25 minutes ran 0.417."""
    return round(x) if abs(x - round(x)) < 1e-6 else round(x, 6)


def document(h: Hourly, address: str, project: str, synthetic: bool) -> dict | str:
    """The file, or why there is none. It has the latest hours without a gap in the number of
    instances; a load that is not known stays unknown."""
    out: dict[str, Any] = {"synthetic": synthetic, "resource_id": address}
    out |= {"project": project} if project else {}
    if h.stored_gb:
        assert h.as_of is not None
        return out | {
            "start": _iso(h.as_of),
            "stored_gb": dict(sorted(h.stored_gb.items())),
            "as_of": _iso(h.as_of),
        }
    if h.running and not h.counted and not any(h.running.values()):
        return "its series says that none ever ran, as it does with a wrong label"
    if not h.cpu and (not h.running or any(h.running.values())):
        return "it is not known how busy it was, or how many instances ran"
    if not h.running:
        return "it is not known how many instances ran"
    # Hours in which none ran count too: without them the year has too many.
    first, last = min([*h.cpu, *h.running]), max([*h.cpu, *h.running])
    hours = [first + i * HOUR for i in range(round((last - first) / HOUR) + 1)]
    unknown = [i for i, t in enumerate(hours) if t not in h.running]
    hours = hours[unknown[-1] + 1 :] if unknown else hours
    if not hours:
        return "it is not known how many instances ran at the end"
    gpu = h.gpu or None
    cpu = [h.cpu.get(t) if gpu is None or t in gpu else None for t in hours]
    out |= {
        "start": _iso(hours[0]),
        "interval_hours": 1,
        "running": [_count(h.running[t]) for t in hours],
        "cpu": cpu,
    }
    out |= {"gpu": [gpu.get(t) for t in hours]} if gpu else {}
    if h.requests:
        if any(t not in h.requests for t in hours):
            return "its requests are not known for every hour"
        out["requests"] = [math.ceil(h.requests[t]) for t in hours]
    return out
