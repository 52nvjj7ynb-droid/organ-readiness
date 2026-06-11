#!/usr/bin/env python3
"""
Knowledge-Readiness Organ — extracted decision logic from discovery-engine.

A pure decider that scores "are we ready to start building the tool?" from a
handed-in batch of completed interviews and the facts Claude already
extracted into each interview's ``key_facts``. It splits the headline number
into four transparent sub-scores (breadth / depth / corroboration / role
coverage), produces a per-theme chart breakdown, a ranked list of
"next best interview" recommendations, and a readiness band.

This is the pure core of discovery-engine's ``app/services/readiness.py``
(``compute`` + ``_score_breadth`` / ``_score_depth`` / ``_score_corroboration``
/ ``_score_role_coverage`` + the ``_tokens`` / ``_similar`` / ``_role_bucket``
helpers). The impure parts are the spine's job:
  * pulling the completed interviews from the DB
    (``Interview.query.filter_by(status="completed").all()``) — the organ is
    *handed* the interview dicts in ``state.interviews``, it never queries,
  * reading each interview's ``key_facts`` / ``job_role`` /
    ``business_function`` off the ORM row — the spine flattens those onto the
    handed-in dicts; the organ reads them as plain JSON.

The scoring constants (the 7 themes, the 5 must-hear-from role buckets, the
sub-score weights, the confidence→number map) are the organ's own knobs —
ported verbatim from the source module and exposed via ``context`` overrides
for non-ops theme packs, but they are NOT input ports (they parameterise the
decision, they are not state the spine feeds per call).

Contract (see CONTRACT.md):
  INPUT state: {
    "interviews": [                              # completed interviews
      {"id": 12,                                 # source interview id (dedup key)
       "job_role": "Yard Planner",              # used for role-bucket matching
       "business_function": "Planning",         # used for role-bucket matching
       "key_facts": [                           # Claude-extracted facts
         {"theme": "process",                   # one of the 7 themes (or other)
          "confidence": "high",                 # high / medium / low
          "fact": "Shift rota is built in Excel ..."},
         ...
       ]},
      ...
    ]
  }

  INPUT context (all optional — organ works with context absent): {
    "themes": ["process", ...],                 # override the 7 default themes
    "role_buckets": {"Planning": ["plan", ...]},# override the role-bucket map
    "weights": {"breadth": 0.35, ...},          # override the sub-score weights
    "breadth_min_strong": 3                      # facts/theme to count "covered"
  }

  OUTPUT: {
    "output": {
      "overall": int,                # 0..100 weighted headline
      "band": str,                   # ready / nearly / early / seed
      "band_label": str,             # human label for the band
      "sub_scores": [ {key,label,pct,weight,detail}, ... ],
      "per_theme": [ {theme,label,total,high,medium,low,ready}, ... ],
      "role_counts": { "<bucket>": int, ..., "Unclassified": int },
      "recommendations": [ {kind,priority,text}, ... ],
      "interview_count": int,
      "fact_count": int
    },
    "rationale": str,
    "self_metric": { "confidence": float, "decision_path": str,
                     "overall": int, "interview_count": int }
  }

The organ is pure: all inputs via JSON, no DB/network/clock calls,
deterministic, stdlib-only, fail-safe to a zero/seed report (never a
confident-wrong "ready to build") on malformed / empty ``state``.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter, defaultdict

# ---------------------------------------------------------------------
# Scoring constants — ported verbatim from
# app/services/readiness.py (THEMES / ROLE_BUCKETS / WEIGHTS / _CONF_NUM /
# _STOP). Overridable via ``context`` for non-ops theme packs; not ports.
# ---------------------------------------------------------------------
_DEFAULT_THEMES = (
    "process", "data_location", "pain_point", "time_spent",
    "business_impact", "risk_safety", "labour_cost",
)
_DEFAULT_ROLE_BUCKETS: dict[str, tuple[str, ...]] = {
    "Planning":  ("plan", "schedul", "rota", "resource"),
    "Operations": ("ops", "operation", "stevedor", "gang", "warehouse", "rail"),
    "HSE":        ("hse", "safety", "health"),
    "HR / Competence": ("hr", "people", "training", "competenc"),
    "Finance / Commercial": ("finance", "commercial", "contract", "account"),
}
_DEFAULT_WEIGHTS = {
    "breadth":       0.35,
    "depth":         0.25,
    "corroboration": 0.20,
    "role_coverage": 0.20,
}
_DEFAULT_BREADTH_MIN_STRONG = 3

_CONF_NUM = {"high": 3, "medium": 2, "low": 1}

_STOP = frozenset("""
a an the and or of to in on at for with as is are was were be been being
this that those these it its they them we us our i you your he she his
her which who whose what when where why how so if but not no do does did
""".split())


# ---------------------------------------------------------------------------
# Helpers (ported verbatim, adapted to read plain dicts not ORM rows)
# ---------------------------------------------------------------------------
def _tokens(s: str) -> set:
    """Cheap bag-of-content-words for fuzzy-matching two facts."""
    s = (s or "").lower()
    words = re.findall(r"[a-z][a-z0-9']{2,}", s)
    return {w for w in words if w not in _STOP}


def _similar(a: str, b: str, threshold: float = 0.55) -> bool:
    """True if two fact strings share enough content words. Jaccard-ish."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    overlap = len(ta & tb)
    smaller = min(len(ta), len(tb))
    return (overlap / smaller) >= threshold


def _role_bucket(iv: dict, role_buckets: dict):
    """Return the first role bucket this interview's role/function matches."""
    if not isinstance(iv, dict):
        return None
    probe = f"{iv.get('business_function') or ''} {iv.get('job_role') or ''}".lower()
    for bucket, keywords in role_buckets.items():
        if any(k in probe for k in keywords):
            return bucket
    return None


# ---------------------------------------------------------------------------
# Sub-score calculators (ported verbatim)
# ---------------------------------------------------------------------------
def _score_breadth(facts_by_theme: dict, themes, min_strong: int):
    """% of themes that have >= ``min_strong`` medium-or-higher facts."""
    thin = []
    covered = 0
    for t in themes:
        rows = facts_by_theme.get(t, [])
        strong = [r for r in rows if (r.get("confidence") or "medium") != "low"]
        if len(strong) >= min_strong:
            covered += 1
        else:
            thin.append(t)
    pct = int(round(100 * covered / len(themes))) if themes else 0
    return pct, thin


def _score_depth(all_facts: list) -> int:
    """Average confidence across all facts, mapped onto 0–100."""
    if not all_facts:
        return 0
    vals = [_CONF_NUM.get((f.get("confidence") or "medium").lower(), 2)
            for f in all_facts]
    avg = sum(vals) / len(vals)
    return int(round((avg - 1) * 50))


def _score_corroboration(facts_by_theme: dict):
    """% of facts independently corroborated by another interview.

    Returns (pct, corroborated_count, total_count)."""
    total = 0
    corroborated = 0
    for theme, rows in facts_by_theme.items():
        by_iv: dict = defaultdict(list)
        for r in rows:
            by_iv[r.get("interview_id") if r.get("interview_id") is not None else -1].append(r)

        iv_ids = list(by_iv.keys())
        for iv_id in iv_ids:
            for fact in by_iv[iv_id]:
                total += 1
                text = fact.get("fact") or ""
                for other_iv in iv_ids:
                    if other_iv == iv_id:
                        continue
                    if any(_similar(text, o.get("fact") or "") for o in by_iv[other_iv]):
                        corroborated += 1
                        break
    pct = int(round(100 * corroborated / total)) if total else 0
    return pct, corroborated, total


def _score_role_coverage(interviews: list, role_buckets: dict):
    """% of must-hear-from role buckets we've interviewed at least once."""
    counts = {b: 0 for b in role_buckets}
    counts["Unclassified"] = 0
    for iv in interviews:
        bucket = _role_bucket(iv, role_buckets)
        counts[bucket if bucket else "Unclassified"] += 1
    covered = sum(1 for b in role_buckets if counts[b] > 0)
    pct = int(round(100 * covered / len(role_buckets))) if role_buckets else 0
    return pct, counts


# ---------------------------------------------------------------------------
# Report builder + envelope
# ---------------------------------------------------------------------------
def _compute_report(interviews: list, themes, role_buckets, weights, min_strong: int):
    """The pure readiness pipeline. ``interviews`` is a (possibly empty) list
    of plain interview dicts; malformed entries are skipped silently. Always
    returns a dict carrying EXACTLY the nine declared output ports so the
    ports-conformance writes-exactly check holds on every path."""
    # Flatten facts once, tagged with source interview id for corroboration.
    all_facts: list = []
    facts_by_theme: dict = {t: [] for t in themes}
    for iv in interviews:
        if not isinstance(iv, dict):
            continue
        for f in iv.get("key_facts") or []:
            if not isinstance(f, dict):
                continue
            enriched = {
                **f,
                "interview_id": iv.get("id"),
                "source_role": iv.get("job_role"),
                "source_function": iv.get("business_function"),
            }
            all_facts.append(enriched)
            theme = f.get("theme") or ""
            if theme in facts_by_theme:
                facts_by_theme[theme].append(enriched)

    # --- sub-scores ---------------------------------------------------
    breadth_pct, thin_themes = _score_breadth(facts_by_theme, themes, min_strong)
    depth_pct = _score_depth(all_facts)
    corrob_pct, corrob_n, corrob_total = _score_corroboration(facts_by_theme)
    role_pct, role_counts = _score_role_coverage(interviews, role_buckets)

    # --- overall -----------------------------------------------------
    overall = int(round(
        breadth_pct * weights.get("breadth", 0) +
        depth_pct * weights.get("depth", 0) +
        corrob_pct * weights.get("corroboration", 0) +
        role_pct * weights.get("role_coverage", 0)
    ))

    # --- per-theme breakdown for the chart ---------------------------
    per_theme = []
    for t in themes:
        rows = facts_by_theme[t]
        conf_counts = Counter((r.get("confidence") or "medium").lower() for r in rows)
        per_theme.append({
            "theme": t,
            "label": t.replace("_", " ").title(),
            "total": len(rows),
            "high":   conf_counts.get("high", 0),
            "medium": conf_counts.get("medium", 0),
            "low":    conf_counts.get("low", 0),
            "ready":  (len([r for r in rows
                            if (r.get("confidence") or "medium") != "low"]) >= min_strong),
        })

    # --- "next best interview" list ----------------------------------
    recs: list = []
    for theme in thin_themes:
        recs.append({
            "kind": "theme",
            "priority": "high",
            "text": (
                f"Probe {theme.replace('_', ' ')} deeper — only "
                f"{len(facts_by_theme.get(theme, []))} fact(s) so far. "
                f"Aim for {min_strong}+ at medium-or-better confidence."
            ),
        })
    for bucket in role_buckets:
        if role_counts.get(bucket, 0) == 0:
            recs.append({
                "kind": "role",
                "priority": "high",
                "text": (
                    f"Book an interview with someone in {bucket} — we "
                    "haven't heard from this group yet."
                ),
            })
    if len(all_facts) >= 10 and corrob_pct < 30:
        recs.append({
            "kind": "corroboration",
            "priority": "medium",
            "text": (
                f"Corroboration is only {corrob_pct}% — many claims rest on "
                "a single interview. Cross-check key findings with a second voice."
            ),
        })

    # --- readiness band ----------------------------------------------
    if overall >= 75:
        band, band_label = "ready", "Ready to start build"
    elif overall >= 55:
        band, band_label = "nearly", "Nearly there — close the gaps below"
    elif overall >= 30:
        band, band_label = "early", "Early stage — keep interviewing"
    else:
        band, band_label = "seed", "Seed stage — too early to commit scope"

    return {
        "overall": overall,
        "band": band,
        "band_label": band_label,
        "sub_scores": [
            {"key": "breadth", "label": "Theme breadth",
             "pct": breadth_pct, "weight": weights.get("breadth", 0),
             "detail": (
                f"{len(themes) - len(thin_themes)} of {len(themes)} themes have "
                f"{min_strong}+ medium-or-better facts"
                + (f"; thin: {', '.join(thin_themes)}" if thin_themes else ""))},
            {"key": "depth", "label": "Answer depth",
             "pct": depth_pct, "weight": weights.get("depth", 0),
             "detail": f"Average confidence across {len(all_facts)} fact(s)"},
            {"key": "corroboration", "label": "Corroboration",
             "pct": corrob_pct, "weight": weights.get("corroboration", 0),
             "detail": (
                f"{corrob_n} of {corrob_total} facts independently confirmed by "
                "another interview")},
            {"key": "role_coverage", "label": "Role coverage",
             "pct": role_pct, "weight": weights.get("role_coverage", 0),
             "detail": ", ".join(
                f"{b}: {role_counts.get(b, 0)}" for b in role_buckets)},
        ],
        "per_theme": per_theme,
        "role_counts": role_counts,
        "recommendations": recs,
        "interview_count": len(interviews),
        "fact_count": len(all_facts),
    }


def _envelope(report: dict, *, confidence, decision_path, rationale):
    """Wrap the report in the standard organ envelope. ``output`` always
    carries EXACTLY the nine declared output ports."""
    return {
        "output": report,
        "rationale": rationale,
        "self_metric": {
            "confidence": confidence,
            "decision_path": decision_path,
            "overall": report["overall"],
            "interview_count": report["interview_count"],
        },
    }


def _coerce_themes(raw):
    if isinstance(raw, (list, tuple)) and raw and all(isinstance(t, str) for t in raw):
        return tuple(raw)
    return _DEFAULT_THEMES


def _coerce_role_buckets(raw):
    if isinstance(raw, dict) and raw:
        clean = {}
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, (list, tuple)):
                clean[k] = tuple(str(x) for x in v)
        if clean:
            return clean
    return _DEFAULT_ROLE_BUCKETS


def _coerce_weights(raw):
    if isinstance(raw, dict) and raw:
        merged = dict(_DEFAULT_WEIGHTS)
        for k, v in raw.items():
            if k in merged and isinstance(v, (int, float)):
                merged[k] = float(v)
        return merged
    return dict(_DEFAULT_WEIGHTS)


def _coerce_min_strong(raw):
    try:
        if raw is None:
            return _DEFAULT_BREADTH_MIN_STRONG
        return max(1, int(raw))
    except (TypeError, ValueError):
        return _DEFAULT_BREADTH_MIN_STRONG


def decide(state: dict, context: dict | None = None) -> dict:
    """Score knowledge-readiness from a handed-in batch of completed
    interviews. Pure, deterministic, fail-safe to a zero/seed report."""
    context = context or {}
    try:
        themes = _coerce_themes(context.get("themes"))
        role_buckets = _coerce_role_buckets(context.get("role_buckets"))
        weights = _coerce_weights(context.get("weights"))
        min_strong = _coerce_min_strong(context.get("breadth_min_strong"))

        if not isinstance(state, dict) or not state:
            report = _compute_report([], themes, role_buckets, weights, min_strong)
            return _envelope(
                report,
                confidence=0.3,
                decision_path="empty_state",
                rationale=(
                    "No state supplied — no interviews to score, "
                    "seed stage (too early to commit scope)."
                ),
            )

        interviews = state.get("interviews")
        if not isinstance(interviews, list) or not interviews:
            report = _compute_report([], themes, role_buckets, weights, min_strong)
            return _envelope(
                report,
                confidence=0.3,
                decision_path="no_interviews",
                rationale=(
                    "No completed interviews in batch — nothing to score, "
                    "seed stage."
                ),
            )

        report = _compute_report(interviews, themes, role_buckets, weights, min_strong)
        band = report["band"]
        rationale = (
            f"Scored {report['interview_count']} completed interview(s) / "
            f"{report['fact_count']} fact(s): overall readiness "
            f"{report['overall']}/100 ({band}). "
            f"{len(report['recommendations'])} recommendation(s) to raise it."
        )
        return _envelope(
            report,
            confidence=1.0,
            decision_path="evaluated",
            rationale=rationale,
        )
    except Exception as e:  # noqa: BLE001 — fail-safe to the conservative report
        # Re-derive defaults so the envelope still carries all nine ports.
        report = _compute_report(
            [], _DEFAULT_THEMES, _DEFAULT_ROLE_BUCKETS,
            dict(_DEFAULT_WEIGHTS), _DEFAULT_BREADTH_MIN_STRONG,
        )
        return _envelope(
            report,
            confidence=0.0,
            decision_path="decision_error",
            rationale=f"Organ error ({e}) — failing safe to a seed-stage report.",
        )


def main() -> int:
    path = os.environ.get("ORGAN_INPUT")
    raw = open(path).read() if path else sys.stdin.read()
    try:
        payload = json.loads(raw)
        state = payload["state"]
    except Exception as e:
        print(json.dumps({"error": f"invalid input: {e}"}), file=sys.stderr)
        return 1
    print(json.dumps(decide(state, payload.get("context")), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
