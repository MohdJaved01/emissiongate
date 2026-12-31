from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest
from hypothesis import settings

from emissiongate.config import PACKAGE_DATA, load_settings
from emissiongate.core.factors import Factors
from emissiongate.estate.generator import generate
from emissiongate.tools.tf import TofuConfig, TofuError, check_ready

ROOT = Path(__file__).resolve().parents[1]
SKIPPED: list[str] = []

# The same examples in every run, so that a pull request never fails by chance. `search` is for
# security.yml, which looks for new ones; it prints how to make a failure again.
settings.register_profile("same", derandomize=True, database=None, deadline=None, max_examples=150)
settings.register_profile(
    "search", database=None, deadline=None, max_examples=20_000, print_blob=True
)
settings.load_profile("same")


@dataclass(frozen=True)
class EstatePaths:
    data_dir: Path
    tf_dir: Path
    manifest: dict


@pytest.fixture(scope="session")
def factors() -> Factors:
    return Factors.load()


@pytest.fixture(scope="session")
def estate(tmp_path_factory: pytest.TempPathFactory, factors: Factors) -> EstatePaths:
    base = tmp_path_factory.mktemp("estate42")
    data, tf = base / "data", base / "estate"
    manifest = generate(42, data, tf, PACKAGE_DATA / "tofu" / "versions.tf", factors)
    return EstatePaths(data, tf, manifest)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.skipped:
        SKIPPED.append(report.nodeid)


def pytest_sessionfinish(session: pytest.Session) -> None:
    """In CI (EG_REQUIRE_TOFU=1) a skipped test fails the run, however it was skipped: the threat
    model cites these tests as proof."""
    if os.environ.get("EG_REQUIRE_TOFU") == "1" and SKIPPED:
        print("\nskipped, but CI requires every test:", *sorted(set(SKIPPED)), sep="\n  ")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def tofu_missing(reason: str) -> None:
    """Skip a tofu test, or fail it where CI requires tofu (EG_REQUIRE_TOFU=1): coverage the
    threat model cites must not vanish quietly, for example inside the sandbox."""
    if os.environ.get("EG_REQUIRE_TOFU") == "1":
        pytest.fail(f"tofu is required here: {reason}")
    pytest.skip(reason)


@pytest.fixture(name="tofu_missing", scope="session")
def _tofu_missing_fixture() -> Callable[[str], None]:
    return tofu_missing


@pytest.fixture(scope="session")
def tofu_cfg() -> TofuConfig:
    settings = load_settings(ROOT)
    cfg = TofuConfig(
        bin=settings.tofu_bin,
        plugin_dir=ROOT / ".tofu-providers",
        data_dir=ROOT / ".eg-cache" / "tofu-data",
    )
    try:
        check_ready(cfg)
    except TofuError as exc:
        tofu_missing(f"tofu not available: {exc}")
    return cfg


def make_context(tmp: Path, estate: EstatePaths, factors: Factors, mode: str = "offline"):
    import json
    from datetime import UTC, date, datetime

    from emissiongate.agents.context import RunContext
    from emissiongate.core.ledger import Ledger
    from emissiongate.core.policy import Policy
    from emissiongate.core.prices import parse

    settings = load_settings(ROOT)
    ledger = Ledger(tmp / "ledger.sqlite", "test-run", lambda: datetime(2026, 10, 5, tzinfo=UTC))
    prices = json.loads((estate.data_dir / "prices_synthetic.json").read_text(encoding="utf-8"))
    return RunContext(
        run_id="test-run",
        run_dir=tmp,
        mode=mode,
        data_dir=estate.data_dir,
        estate_dir=estate.tf_dir,
        factors=factors,
        policy=Policy.from_docs(settings.policy(), settings.suppressions()),
        ledger=ledger,
        tofu=TofuConfig(
            bin=settings.tofu_bin,
            plugin_dir=ROOT / ".tofu-providers",
            data_dir=ROOT / ".eg-cache" / "tofu-data",
        ),
        today=date(2026, 10, 5),
        now=datetime(2026, 10, 5, tzinfo=UTC),
        origin="synthetic",
        prices=parse(prices, is_synthetic=True),
    )


@pytest.fixture(scope="session")
def strategy(tmp_path_factory: pytest.TempPathFactory, estate: EstatePaths, factors: Factors):
    import plandocs as d

    from emissiongate.agents import collector, quantifier, strategist
    from emissiongate.core import planjson
    from emissiongate.estate.generator import SPECS

    ctx = make_context(tmp_path_factory.mktemp("run"), estate, factors)
    with closing(ctx.ledger):
        facts, skipped = collector.collect(ctx, planjson.planned(d.estate(SPECS)))
        assert skipped == []
        records, _ = quantifier.quantify(ctx, facts)
        yield ctx, records, strategist.strategise(ctx, facts, records)
