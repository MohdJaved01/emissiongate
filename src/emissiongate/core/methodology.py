"""The version of docs/METHODOLOGY.md that the figures of this package follow (ADR-0041).

It changes when the same input can give another figure or another range: a formula, a factor source,
an assumption, or what is in scope. New instance types or regions do not change it; the factors
have their own version. `tests/unit/test_methodology.py` holds it to the document.
"""

from __future__ import annotations

METHODOLOGY_VERSION = "1.3"
# The versions by which the same facts give the same figures in the gate as now, so its older runs
# can still be replayed, published and compared. 1.2 changed how the sweep values a fix, and what
# counts as a fact. 1.3 changed only ranges. `tests/unit/test_compat.py` replays older runs.
GATE_VERSIONS = ("1.1", "1.2", "1.3")
# Those whose ranges had no second grid value in the US: replayed without it (ADR-0074).
NO_US_GRID = ("1.1", "1.2")
# One sentence for every comment and check: what a figure is, and what it leaves out.
SCOPE = (
    "Operational emissions of the electricity that the resources use, location-based. Not counted: "
    "making the hardware, network traffic, and storage inside managed services"
)
