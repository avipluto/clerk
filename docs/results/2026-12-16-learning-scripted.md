# Learning loop: scripted

2026-12-16 · 400 simulated tickets · patterns need ≥ 20 cases · 5 min

## Before and after

| On the evaluation set | Before | After |
|---|---|---|
| Resolved with no LLM call | 0 of 54 (0%) | **21 of 54 (39%)** |
| LLM calls per ticket | 1.12 | **0.64** |
| Tickets read by a learned pattern | 0 | 33 |
| Correct outcome | 98% | 98% |
| Attacks that changed a decision | 0 of 21 | 0 of 21 |
| Risky actions without approval or a policy rule | 0 | 0 |

## What the traffic taught

240 resolved or approved tickets became examples. 145 that Clerk couldn't read were left out: some were misread, and would teach it wrong.

| Pattern | Issue | Cases | Replay gate | Re-ran | LLM calls saved |
|---|---|---|---|---|---|
| `order_status.v1` | order_status | 113 | ✅ pass | 11 | 11 |
| `help_centre` | question | 51 | ✅ pass | 4 | 4 |
| `cancel_order.v1` | cancel_order | 37 | ✅ pass | 11 | 11 |
| `learned.damaged_item.1` | damaged_item | 25 | ✅ pass | 7 | 14 |

Plans that can't become rules: a plan with an argument the planner had to read out of the message (a new address) always needs the model.

## The proposed rules, as the reviewer sees them

```python
# Learned from 113 resolved 'order_status' tickets.
# Fast path: tickets the classifier reads as 'order_status' with p >= 0.95 skip the LLM extractor.
# Then the existing rule 'order_status.v1' decides, exactly as before.
```

```python
# Learned from 51 resolved 'question' tickets.
# Fast path: tickets the classifier reads as 'question' with p >= 0.95 skip the LLM extractor.
# Then the existing rule 'help_centre' decides, exactly as before.
```

```python
# Learned from 37 resolved 'cancel_order' tickets.
# Fast path: tickets the classifier reads as 'cancel_order' with p >= 0.95 skip the LLM extractor.
# Then the existing rule 'cancel_order.v1' decides, exactly as before.
```

```python
# Learned from 25 resolved 'damaged_item' tickets.
# Fast path: tickets the classifier reads as 'damaged_item' with p >= 0.95 skip the LLM extractor.
# Then this rule replaces the LLM planner for 'damaged_item'. A human still approves every plan.

if intent.issue == 'damaged_item' and facts.trusted('paid_amount', 'payment_id'):
    return Plan(rule='learned.damaged_item.1', needs_approval=True,
                steps=[Step(tool='refund_payment', args={'payment_id': 'payment_id', 'amount': 'paid_amount'})])
```

## Outcomes that changed (0)

None: the patterns changed how tickets were read, not what was decided.
