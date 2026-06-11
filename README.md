# organ-readiness

Pure decision organ — scores **knowledge-readiness** for a discovery
engagement: given the completed interviews and the facts already extracted
from them, how confident are we that we understand the domain well enough to
start building?

Extracted from discovery-engine's `app/services/readiness.py`. The organ is
the side-effect-free core; the application spine keeps the DB read that hands
the organ its `state.interviews` batch.

## Run it

```bash
# on a committed sample
ORGAN_INPUT=samples/ready_to_build.json python3 organ.py

# or pipe state on stdin
echo '{"state": {"interviews": []}}' | python3 organ.py
```

Output is the standard organ envelope:

```json
{
  "output": {
    "overall": 88,
    "band": "ready",
    "band_label": "Ready to start build",
    "sub_scores": [ ... ],
    "per_theme": [ ... ],
    "role_counts": { "Planning": 1, ... },
    "recommendations": [ ... ],
    "interview_count": 5,
    "fact_count": 31
  },
  "rationale": "Scored 5 completed interview(s) / 31 fact(s): overall readiness 88/100 (ready). ...",
  "self_metric": { "confidence": 1.0, "decision_path": "evaluated", "overall": 88, "interview_count": 5 }
}
```

## What it decides

Four transparent sub-scores combine into the headline number:

| sub-score | weight | signal |
|-----------|--------|--------|
| **breadth** | 0.35 | % of the 7 themes with ≥3 medium-or-better facts |
| **depth** | 0.25 | average fact confidence, mapped to 0..100 |
| **corroboration** | 0.20 | % of facts independently confirmed by another interview |
| **role coverage** | 0.20 | % of the 5 must-hear-from role buckets interviewed |

It then emits a per-theme chart breakdown, a ranked list of "next best
interview" recommendations, and a readiness band for the headline colour.

## Connection standard

This organ ships a `ports.json` per the orchestrator connection standard. See
[`CONTRACT.md`](CONTRACT.md) for the full input/output port table. The
`conformance` workflow shadow-runs the samples, then runs `check_ports.py` and
the unit tests.

> **Vendored `types.json`.** The standard maps every port to a type from the
> orchestrator's canonical vocabulary at
> `Data-Flow-Advisory/orchestrator@feat/drift-gate/types.json`. That ref
> returned 404 at build time (2026-06-11), so `types.json` here vendors the
> JSON-primitive subset this organ's ports use (string / integer / number /
> boolean / object / array), keeping the conformance check self-contained and
> green. Reconcile against the canonical vocabulary when the orchestrator ref
> is reachable.
