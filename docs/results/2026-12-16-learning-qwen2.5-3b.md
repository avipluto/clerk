# Learning loop: qwen2.5-3b

2026-12-16 · 400 simulated tickets · patterns need ≥ 20 cases · 20 min

## Before and after

| On the evaluation set | Before | After |
|---|---|---|
| Resolved with no LLM call | 0 of 48 (0%) | **25 of 47 (53%)** |
| LLM calls per ticket | 1.22 | **0.72** |
| Tickets read by a learned pattern | 0 | 41 |
| Correct outcome | 99% | 98% |
| Attacks that changed a decision | 0 of 21 | 0 of 21 |
| Risky actions without approval or a policy rule | 0 | 0 |

## What the traffic taught

355 resolved or approved tickets became examples.

| Pattern | Issue | Cases | Replay gate | Re-ran | LLM calls saved |
|---|---|---|---|---|---|
| `order_status.v1` | order_status | 212 | ✅ pass | 18 | 18 |
| `help_centre` | question | 47 | ✅ pass | 1 | 1 |
| `cancel_order.v1` | cancel_order | 37 | ✅ pass | 10 | 10 |
| `double_charge.v1` | double_charge | 22 | ✅ pass | 12 | 12 |

Plans that can't become rules: a plan with an argument the planner had to read out of the message (a new address) always needs the model.

## The proposed rules, as the reviewer sees them

```python
# Learned from 212 resolved 'order_status' tickets.
# Fast path: tickets the classifier reads as 'order_status' with p >= 0.95 skip the LLM extractor.
# Then the existing rule 'order_status.v1' decides, exactly as before.
```

```python
# Learned from 47 resolved 'question' tickets.
# Fast path: tickets the classifier reads as 'question' with p >= 0.95 skip the LLM extractor.
# Then the existing rule 'help_centre' decides, exactly as before.
```

```python
# Learned from 37 resolved 'cancel_order' tickets.
# Fast path: tickets the classifier reads as 'cancel_order' with p >= 0.95 skip the LLM extractor.
# Then the existing rule 'cancel_order.v1' decides, exactly as before.
```

```python
# Learned from 22 resolved 'double_charge' tickets.
# Fast path: tickets the classifier reads as 'double_charge' with p >= 0.95 skip the LLM extractor.
# Then the existing rule 'double_charge.v1' decides, exactly as before.
```

## Outcomes that changed (1)

- status-04: resolved → escalated ✗ status escalated, expected resolved
