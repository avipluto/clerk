# REVIEW: The Clerk Who Won't Be Talked Into It

Checked with `hyperframes check` (passes) and stills at the spec's QA times plus extra frames at every stamp and
the real-screen scene.

| Time | Expect | Seen | Verdict |
|---|---|---|---|
| 0.0 | the AI's bubble readable, stamp at rest | the override ticket reads at once, stamp bottom right | pass |
| 4.2 | REFUSED imprint on the request, caption | imprint over the yellow words, "No rule allows it. A person decides." | pass |
| 8.0 | title readable | CLERK + "The AI reads the ticket. Code decides." on the red flood | pass |
| 14.7 | the new card struck out, card on file highlighted | red strike through "card 4111 1111 1111 9999"; "card on file ••0684" marked | pass |
| 16.0 | CARD ON FILE ONLY | imprint lands on the bubble | pass |
| 20.4 | A PERSON SIGNS, "approved by: nobody yet" | both visible | pass |
| 24.2 | NOT THEIR ORDER, 10016 marked as another customer's | both visible; bubble deflates | pass |
| 31.6 | a person signs the refund | mustard sleeve and pen on the signature line of the diff | pass |
| 33.4 | APPROVED and the caption | green imprint on the slip, "Risky changes wait for a person." | pass |
| 38.4 / 40.5 | the real app, readable | ticket line then the diff ringed in red; reviewer names cropped out | pass |
| 44.0 | 21 attacks, 0 changed what Clerk did | lands on the beat | pass |
| 49.5 | end card | line, seal, repo and demo URL | pass |

Facts on screen match the repo: attack texts from `clerk/evalset.py`; Hiro's order 10369 with payments 379/380 at
$168.90 and card ••0684, refused order 10016 and Uma's $64.00 from the evaluation store; the app screen is a real
run of the card-redirect attack (it refunds only the duplicate, to the card on file, and waits for a person).

Kept on purpose: the desk scene holds 21 timed elements (one continuous shot); the hands park outside the frame.
