# organ-readiness — contract

A pure decision organ: scores **knowledge-readiness** ("are we ready to start
building the tool?") from a handed-in batch of completed discovery interviews
and the facts Claude has already extracted into each interview's `key_facts`.

Extracted from discovery-engine's `app/services/readiness.py`
(`compute` + the four `_score_*` sub-scorers + the `_tokens` / `_similar` /
`_role_bucket` helpers). The organ is the **pure core**; the spine keeps the
impure parts (the `Interview.query.filter_by(status="completed")` DB read that
produces `state.interviews`).

## decide(state, context) -> envelope

### INPUT — `state`
| key | type | required | meaning |
|-----|------|----------|---------|
| `interviews` | array | yes | completed interviews, each `{id, job_role, business_function, key_facts:[{theme, confidence, fact}]}` |

### INPUT — `context` (all optional; these are knobs, **not** ports)
| key | type | meaning |
|-----|------|---------|
| `themes` | array | override the 7 default themes |
| `role_buckets` | object | override the must-hear-from role-bucket map |
| `weights` | object | override the four sub-score weights |
| `breadth_min_strong` | integer | facts/theme needed to count a theme "covered" (default 3) |

### OUTPUT — `output`
| key | type | meaning |
|-----|------|---------|
| `overall` | integer | 0..100 weighted headline score |
| `band` | string | `ready` / `nearly` / `early` / `seed` |
| `band_label` | string | human label for the band |
| `sub_scores` | array | `{key, label, pct, weight, detail}` per sub-score |
| `per_theme` | array | `{theme, label, total, high, medium, low, ready}` per theme |
| `role_counts` | object | interviews seen per role bucket (+ `Unclassified`) |
| `recommendations` | array | ranked `{kind, priority, text}` next-best actions |
| `interview_count` | integer | interviews scored |
| `fact_count` | integer | total facts scored |

The envelope also carries `rationale` (string) and `self_metric`
(`{confidence, decision_path, overall, interview_count}`). These are sibling
keys of `output`, not ports.

## Purity guarantees
* No DB, no network, no clock, stdlib-only, deterministic.
* Fail-safe: malformed / empty `state` returns a **zero / seed-stage** report
  (never a confident-wrong "ready to build"). Every code path emits all nine
  output ports.

## Ports & conformance
`ports.json` declares the inputs/outputs above, each typed against the
vocabulary in `types.json`. `check_ports.py` (run in CI) asserts:
1. `ports.json` parses and has the right shape;
2. every port type exists in the vocabulary;
3. `decide()` reads exactly the declared input names from `state`;
4. `decide()` writes exactly the declared output names under `output`
   (union across the committed samples + skip/empty paths).
