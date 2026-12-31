"""Automated tests for StabiliserPredictor."""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from stabiliser_engine import StabiliserPredictor  # noqa: E402

PRED = StabiliserPredictor(ROOT / "stabiliser_training_data.csv", ROOT / "materials.csv")


def test_lead_candidates_sum_100_and_no_blocked_materials() -> None:
    res = PRED.design(
        system="Lead",
        crt_min=28,
        crt_max=36,
        ash_min=35,
        ash_max=45,
        pb_min=25,
        pb_max=40,
        application="Pipe",
        n_new=5,
    )
    assert len(res["generated"]) > 0
    for rec in res["generated"]:
        total = sum(rec["ingredients"].values())
        assert abs(total - 100.0) <= 0.05
        for mat in rec["ingredients"]:
            assert mat not in PRED.do_not_use


def test_cazn_candidates_without_pb_and_sum_100() -> None:
    res = PRED.design(
        system="Ca-Zn",
        crt_min=10,
        crt_max=20,
        ash_min=15,
        ash_max=30,
        application="Pipe",
        n_new=5,
    )
    assert len(res["generated"]) > 0
    for rec in res["generated"]:
        assert abs(sum(rec["ingredients"].values()) - 100.0) <= 0.05
        for mat in rec["ingredients"]:
            assert mat not in PRED.do_not_use


def test_impossible_ranges_flagged_outside_ranges() -> None:
    res = PRED.design(
        system="Lead",
        crt_min=90,
        crt_max=100,
        ash_min=5,
        ash_max=10,
        pb_min=5,
        pb_max=10,
        application="Pipe",
        n_new=5,
    )
    assert res["outside_ranges"] is True
    assert len(res["generated"]) > 0
    assert all(r.get("outside_ranges") is True for r in res["generated"])
