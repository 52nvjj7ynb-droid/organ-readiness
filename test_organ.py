"""Unit tests for the knowledge-readiness organ.

Covers the headline bands (ready / early / seed), the four sub-scores, the
recommendation logic, fail-safe behaviour on malformed state, the
context-override knobs, the envelope shape, and the ports-conformance check
(run as a subprocess so a drift between ports.json and decide() fails CI).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import organ

HERE = os.path.dirname(os.path.abspath(__file__))

_OUTPUT_KEYS = {
    "overall", "band", "band_label", "sub_scores", "per_theme",
    "role_counts", "recommendations", "interview_count", "fact_count",
}


def _load_sample(name):
    with open(os.path.join(HERE, "samples", name)) as f:
        return json.load(f)


def _decide_sample(name):
    payload = _load_sample(name)
    return organ.decide(payload.get("state"), payload.get("context"))


# --- envelope + ports -----------------------------------------------------
def test_envelope_shape():
    res = _decide_sample("ready_to_build.json")
    assert set(res.keys()) == {"output", "rationale", "self_metric"}
    assert isinstance(res["output"], dict)
    assert isinstance(res["rationale"], str)
    sm = res["self_metric"]
    assert set(sm.keys()) == {"confidence", "decision_path", "overall", "interview_count"}


def test_output_keys_exactly_the_ports_on_every_path():
    for name in ("ready_to_build.json", "early_stage.json", "seed_empty.json"):
        out = _decide_sample(name)["output"]
        assert set(out.keys()) == _OUTPUT_KEYS, name
    # skip / error paths too
    for state in ({}, None, {"interviews": []}, {"interviews": "garbage"}):
        out = organ.decide(state, None)["output"]
        assert set(out.keys()) == _OUTPUT_KEYS, repr(state)


# --- bands -----------------------------------------------------------------
def test_ready_sample_scores_high():
    out = _decide_sample("ready_to_build.json")["output"]
    assert out["overall"] >= 75
    assert out["band"] == "ready"
    assert out["band_label"] == "Ready to start build"
    assert out["interview_count"] == 5
    assert out["fact_count"] > 0


def test_early_sample_is_early_or_seed():
    out = _decide_sample("early_stage.json")["output"]
    assert out["band"] in {"early", "seed"}
    assert out["overall"] < 55


def test_seed_empty_is_zero_seed():
    out = _decide_sample("seed_empty.json")["output"]
    assert out["overall"] == 0
    assert out["band"] == "seed"
    assert out["interview_count"] == 0
    assert out["fact_count"] == 0


# --- sub-scores ------------------------------------------------------------
def test_sub_scores_present_and_shaped():
    out = _decide_sample("ready_to_build.json")["output"]
    keys = {s["key"] for s in out["sub_scores"]}
    assert keys == {"breadth", "depth", "corroboration", "role_coverage"}
    for s in out["sub_scores"]:
        assert set(s.keys()) == {"key", "label", "pct", "weight", "detail"}
        assert 0 <= s["pct"] <= 100


def test_breadth_counts_strong_themes():
    out = _decide_sample("ready_to_build.json")["output"]
    breadth = next(s for s in out["sub_scores"] if s["key"] == "breadth")
    # all 7 themes have 3+ medium-or-better facts in the ready sample
    assert breadth["pct"] == 100


def test_role_coverage_full_in_ready_sample():
    out = _decide_sample("ready_to_build.json")["output"]
    role = next(s for s in out["sub_scores"] if s["key"] == "role_coverage")
    assert role["pct"] == 100
    assert out["role_counts"]["Planning"] >= 1
    assert out["role_counts"]["Operations"] >= 1


def test_corroboration_detected_across_interviews():
    out = _decide_sample("ready_to_build.json")["output"]
    corrob = next(s for s in out["sub_scores"] if s["key"] == "corroboration")
    # interviews 1 & 2 echo the same facts -> non-zero corroboration
    assert corrob["pct"] > 0


def test_per_theme_covers_all_seven_themes():
    out = _decide_sample("ready_to_build.json")["output"]
    themes = {t["theme"] for t in out["per_theme"]}
    assert themes == {
        "process", "data_location", "pain_point", "time_spent",
        "business_impact", "risk_safety", "labour_cost",
    }


# --- recommendations -------------------------------------------------------
def test_recommendations_flag_missing_roles_and_thin_themes():
    out = _decide_sample("early_stage.json")["output"]
    kinds = {r["kind"] for r in out["recommendations"]}
    assert "role" in kinds  # HSE / HR / Finance never interviewed
    assert "theme" in kinds  # several themes thin


def test_seed_recommends_everything():
    out = _decide_sample("seed_empty.json")["output"]
    # all 7 themes thin + all 5 role buckets missing = 12 recommendations
    assert len(out["recommendations"]) == 12


# --- fail-safe + overrides -------------------------------------------------
def test_malformed_state_is_fail_safe_seed():
    res = organ.decide({"interviews": "not-a-list"}, None)
    assert res["output"]["band"] == "seed"
    assert res["self_metric"]["decision_path"] == "no_interviews"


def test_malformed_interview_entries_skipped():
    res = organ.decide({"interviews": [None, 42, "x"]}, None)
    assert res["output"]["fact_count"] == 0
    assert res["output"]["interview_count"] == 3  # counted, but no facts


def test_context_overrides_themes_and_weights():
    payload = _load_sample("ready_to_build.json")
    res = organ.decide(payload["state"], {
        "themes": ["process"],
        "weights": {"breadth": 1.0, "depth": 0.0, "corroboration": 0.0, "role_coverage": 0.0},
        "role_buckets": {"Planning": ["plan"]},
    })
    out = res["output"]
    assert {t["theme"] for t in out["per_theme"]} == {"process"}
    # only one theme, fully covered, weight all on breadth -> 100
    assert out["overall"] == 100


def test_breadth_min_strong_override_raises_bar():
    payload = _load_sample("ready_to_build.json")
    strict = organ.decide(payload["state"], {"breadth_min_strong": 99})
    breadth = next(s for s in strict["output"]["sub_scores"] if s["key"] == "breadth")
    assert breadth["pct"] == 0  # impossible bar -> nothing covered


# --- determinism + CLI -----------------------------------------------------
def test_deterministic():
    payload = _load_sample("ready_to_build.json")
    a = organ.decide(payload["state"], payload.get("context"))
    b = organ.decide(payload["state"], payload.get("context"))
    assert a == b


def test_cli_runs_on_sample():
    sample = os.path.join(HERE, "samples", "ready_to_build.json")
    out = subprocess.check_output(
        [sys.executable, os.path.join(HERE, "organ.py")],
        env={**os.environ, "ORGAN_INPUT": sample},
    )
    parsed = json.loads(out)
    assert parsed["output"]["band"] == "ready"


def test_ports_conformance():
    subprocess.run(
        [sys.executable, os.path.join(HERE, "check_ports.py")],
        check=True,
    )
