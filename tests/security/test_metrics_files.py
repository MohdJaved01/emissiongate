"""The load of a resource comes from its own file, and from nowhere else (ADR-0069)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from emissiongate.core import telemetry
from emissiongate.tools import metrics

OF = "aws_instance.web"
SERIES = {"synthetic": True, "start": "2026-10-01T00:00:00Z", "running": [1], "cpu": [0.5]}


@pytest.mark.parametrize(
    "part",
    ["../../outside", "..\\..\\outside", "/etc/outside", "C:/outside", "a\0b", "nul:", "x\n"],
)
def test_an_address_never_leaves_the_directory(tmp_path: Path, part: str) -> None:
    """The key of a `for_each` and the name of a project can be any text."""
    folder = tmp_path / "metrics"
    folder.mkdir()
    (tmp_path / "outside.json").write_text(json.dumps(SERIES), encoding="utf-8")
    for address, project in ((f'{OF}["{part}"]', ""), (OF, part)):
        name = telemetry.file_name(address, project)
        assert name and not set(name) & set('/\\:\0\n"<>|?*')
        assert (folder / f"{name}.json").resolve().parent == folder.resolve()
        assert metrics.find(folder, telemetry.keys(address, project, part, True)) == (None, None)


def test_a_load_of_another_resource_is_not_used(tmp_path: Path) -> None:
    """A copied file, and on some systems the one of `aws_instance.Web`."""
    (key,) = telemetry.keys(OF, "", "", alone=True)
    for whose in ({}, {"resource_id": "aws_instance.Web"}, {"resource_id": OF, "project": "b"}):
        (tmp_path / f"{key.file}.json").write_text(json.dumps(SERIES | whose), encoding="utf-8")
        with pytest.raises(metrics.MetricsError):
            metrics.find(tmp_path, [key])
    assert telemetry.keys(OF, "a", "web", alone=False) == [telemetry.Key(f"a~{OF}", OF, "a")]
