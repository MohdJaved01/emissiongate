"""The extraction script reads CCF's TypeScript as text and stops at anything it does not know."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent.parent / "scripts" / "extract_factors.py"
spec = importlib.util.spec_from_file_location("extract_factors", SCRIPT)
assert spec and spec.loader
ef = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ef)

NAMES = {"P.X": "Xeon", "P.Y": "Yonah", "both": ["Xeon", "Yonah"]}


def test_reads_the_forms_ccf_uses() -> None:
    text = """
    export const T: { [t: string]: string[] } = {
      // a comment with a } in it
      'm5.large': [P.X], /* another */ m5: { large: [2, 8, 0.93], '2xlarge': [8, 32,] },
      [P.Y]: 0.71, x: both,
    }
    export const OTHER = { z: 1 }
    """
    assert ef._const(text, "T", NAMES) == {
        "m5.large": ["Xeon"],
        "m5": {"large": [2, 8, 0.93], "2xlarge": [8, 32]},
        "Yonah": 0.71,
        "x": ["Xeon", "Yonah"],
    }


@pytest.mark.parametrize(
    "body",
    [
        "{ a: P.Z }",  # a name nobody defined
        "{ a: 1, a: 2 }",  # which of the two?
        "{ a: 1 + 2 }",
        "{ ...rest }",
        "{ a: (x) => 1 }",
        "{ a: -1 }",
        "{ a: 1 ",
    ],
)
def test_stops_at_what_it_does_not_know(body: str) -> None:
    with pytest.raises(ef.ExtractError):
        ef._const(f"export const T = {body}", "T", NAMES)


def test_a_table_must_be_there_once() -> None:
    with pytest.raises(ef.ExtractError, match="0 times"):
        ef._const("export const A = { a: 1 }", "T", {})


def _types(**tables: str) -> str:
    empty = dict.fromkeys(
        (
            "EC2_INSTANCE_TYPES",
            "INSTANCE_FAMILY_TO_INSTANCE_TYPE_MAPPING",
            "INSTANCE_TYPE_COMPUTE_PROCESSOR_MAPPING",
            "INSTANCE_TYPE_GPU_PROCESSOR_MAPPING",
            "GPU_INSTANCES_TYPES",
            "RDS_INSTANCE_TYPES",
        ),
        "{}",
    )
    return "\n".join(f"export const {k}: X = {v}" for k, v in (empty | tables).items())


def test_what_is_left_out_has_a_reason() -> None:
    types, rds, excluded = ef._instance_types(
        _types(
            EC2_INSTANCE_TYPES="{ m5: { large: [2, 8, 1] }, inf1: { xlarge: [4, 8, 1] },"
            " z9: { large: [2, 8, 1] }, g5: { xlarge: [4, 16, 1] } }",
            INSTANCE_TYPE_COMPUTE_PROCESSOR_MAPPING="{ 'm5.large': [P.X], 'inf1.xlarge': [P.X],"
            " 'g5.xlarge': [P.X] }",
            INSTANCE_TYPE_GPU_PROCESSOR_MAPPING="{ 'g5.xlarge': [P.Y] }",
            GPU_INSTANCES_TYPES="{ 'g5.xlarge': 1 }",
            RDS_INSTANCE_TYPES="{ 'db.m5.large': 2, 'db.q1.large': 2 }",
        ),
        NAMES,
    )
    assert types == {
        "g5.xlarge": {"vcpu": 4, "memory_gib": 16, "cpu": ["Xeon"], "gpu": "Yonah", "gpu_count": 1},
        "m5.large": {"vcpu": 2, "memory_gib": 8, "cpu": ["Xeon"]},
    }
    assert rds == ["db.m5.large"]
    assert set(excluded) == {"inf1.xlarge", "z9.large", "db.q1.large"}


def test_another_commits_files_are_refused(tmp_path: Path) -> None:
    """They would be published under the pinned commit's name."""
    for name in ef.FILES:
        (tmp_path / Path(name).name).write_text("export const X = {}", encoding="utf-8")
    with pytest.raises(ef.ExtractError, match="not the files of commit"):
        ef.extract(tmp_path)


@pytest.mark.parametrize(
    "tables",
    [
        {"RDS_INSTANCE_TYPES": "{ 'db.m5.large': 4 }"},  # EC2 says 2
        {"GPU_INSTANCES_TYPES": "{ 'm5.large': 1 }"},  # no GPU named
        {"INSTANCE_FAMILY_TO_INSTANCE_TYPE_MAPPING": "{ m5: { large: [2, 8, 1] } }"},  # twice
    ],
)
def test_tables_that_disagree_stop_the_run(tables: dict[str, str]) -> None:
    base = {
        "EC2_INSTANCE_TYPES": "{ m5: { large: [2, 8, 1] } }",
        "INSTANCE_TYPE_COMPUTE_PROCESSOR_MAPPING": "{ 'm5.large': [P.X] }",
    }
    ef._instance_types(_types(**base), NAMES)
    with pytest.raises(ef.ExtractError):
        ef._instance_types(_types(**(base | tables)), NAMES)
