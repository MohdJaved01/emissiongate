"""The version of docs/METHODOLOGY.md that the figures of this package follow (ADR-0041).

It changes when the same input can give another figure or another range: a formula, a factor source,
an assumption, or what is in scope. New instance types or regions do not change it; the factors
have their own version. `tests/unit/test_methodology.py` holds it to the document.
"""

from __future__ import annotations

METHODOLOGY_VERSION = "1.1"
# One sentence for every comment and check: what a figure is, and what it leaves out.
SCOPE = (
    "Operational emissions of the electricity that the resources use, location-based. Not counted: "
    "making the hardware, network traffic, and storage inside managed services"
)
