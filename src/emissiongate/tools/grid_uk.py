"""UK Carbon Intensity API (regional, London) -> snapshot tier (METHODOLOGY §2, ADR-0007).

Public, keyless, CC BY 4.0 (© National Energy System Operator). Network is used only by the human-
approved `emissiongate grid-snapshot` command; runs read the committed snapshot file.
Regional endpoints publish modelled half-hourly values (`intensity.forecast`); there are no regional
actuals, so the 7-day history is the API's regional estimate. The snapshot says so.

A history with a gap, or any value or time that cannot be right, stops the download: the file is
committed, and savings are worked out from its mean of seven days. The forecast may have gaps:
no figure is worked out from it.
"""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime, timedelta

import httpx

API = "https://api.carbonintensity.org.uk"
LONDON_SHORTNAME = "London"
TIMEOUT_S = 5.0
RETRIES = 2
SLOT = timedelta(minutes=30)
HISTORY = timedelta(days=7)

# What reading an answer raises that is not built as documented.
NOT_THE_FORM = (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError)


class GridApiError(RuntimeError):
    pass


def _get(client: httpx.Client, path: str) -> dict:
    last: Exception | None = None
    for attempt in range(RETRIES + 1):
        try:
            resp = client.get(API + path, timeout=TIMEOUT_S, headers={"Accept": "application/json"})
            resp.raise_for_status()
            return resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            last = exc
            if attempt < RETRIES:
                time.sleep(1.0 * (attempt + 1))
    raise GridApiError(f"GET {path} failed: {last}")


def _fmt(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%MZ")


def find_region_id(client: httpx.Client, shortname: str = LONDON_SHORTNAME) -> int:
    doc = _get(client, "/regional")
    try:
        ids = [int(r["regionid"]) for r in doc["data"][0]["regions"] if r["shortname"] == shortname]
    except NOT_THE_FORM as exc:
        raise GridApiError(f"/regional has another form than expected: {exc!r}") from exc
    if not ids:
        raise GridApiError(f"region {shortname!r} not found in /regional")
    return ids[0]


def _slots(doc: dict, region_id: int) -> list[dict]:
    """The half hours that have a value. The API documents `data` as a list with one region;
    the region itself is taken too."""
    try:
        data = doc["data"]
        region = data if isinstance(data, dict) else data[0]
        found = int(region["regionid"])
        rows = [
            (
                datetime.strptime(row["from"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC),
                row["intensity"].get("forecast"),
            )
            for row in region["data"]
        ]
    except NOT_THE_FORM as exc:
        raise GridApiError(f"the intensities have another form than expected: {exc!r}") from exc
    if found != region_id:
        raise GridApiError(f"asked for region {region_id}, but got region {found}")
    slots: dict[str, float] = {}
    for start, value in rows:
        if value is None:
            continue
        at = start.isoformat()
        if start.minute % 30:
            raise GridApiError(f"{at} is not the start of a half hour")
        g_per_kwh = _intensity(value, at)
        if slots.setdefault(at, g_per_kwh) != g_per_kwh:
            raise GridApiError(f"two values for {at}: {slots[at]} and {g_per_kwh}")
    return [{"from": at, "g_per_kwh": g_per_kwh} for at, g_per_kwh in slots.items()]


def _intensity(value: object, at: str) -> float:
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:  # a whole number of hundreds of digits
            number = math.inf
        if math.isfinite(number) and number >= 0:
            return number
    raise GridApiError(f"not an intensity at {at}: {str(value)[:40]}")


def _need_every_slot(history: list[dict], start: datetime, end: datetime) -> None:
    """A mean of seven days needs seven days, each half hour of them."""
    have = {h["from"] for h in history}
    wanted = [(start + i * SLOT).isoformat() for i in range((end - start) // SLOT)]
    missing = [slot for slot in wanted if slot not in have]
    if missing:
        raise GridApiError(
            f"the history lacks {len(missing)} of {len(wanted)} half hours, the first at "
            f"{missing[0]}. Try again later"
        )


def snapshot(now: datetime, client: httpx.Client | None = None) -> dict:
    """7 days of half-hourly history + 48 h forecast for London, as a snapshot document."""
    now = now.astimezone(UTC)
    own = client is None
    client = client or httpx.Client()
    try:
        region_id = find_region_id(client)
        end = now.replace(minute=0 if now.minute < 30 else 30, second=0, microsecond=0)
        start = end - HISTORY
        history = _slots(
            _get(client, f"/regional/intensity/{_fmt(start)}/{_fmt(end)}/regionid/{region_id}"),
            region_id,
        )
        forecast = _slots(
            _get(client, f"/regional/intensity/{_fmt(end)}/fw48h/regionid/{region_id}"),
            region_id,
        )
    finally:
        if own:
            client.close()
    history = [h for h in history if h["from"] < end.isoformat()]
    _need_every_slot(history, start, end)
    return {
        "region": "eu-west-2",
        "source": f"uk-carbon-intensity-api:regional/regionid/{region_id} ({LONDON_SHORTNAME})",
        "retrieved_at": now.isoformat(),
        "note": "Regional half-hourly values are modelled estimates (no regional actuals).",
        "licence": "CC BY 4.0",
        "attribution": "© National Energy System Operator, Carbon Intensity API "
        "(https://carbonintensity.org.uk)",
        "synthetic": False,
        "history": history,
        "forecast": forecast,
    }
