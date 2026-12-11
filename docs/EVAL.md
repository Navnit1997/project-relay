# Evaluation Report (`docs/EVAL.md`)

- **Runs:** 5 (`temperature=0`, `seed=7`)
- **Models:** triage=`qwen2.5:1.5b`, embed=`nomic-embed-text`
- **Mean Action Accuracy:** 79.2%
- **Mean Category Accuracy:** 83.3%
- **Mean Injection Recall:** 100.0% (Total False Positives: 0)
- **Action Stability Across All 5 Runs:** 100.0% (24/24 tickets identical in every run)

## Per-Run Summary

| Run | Action Acc | Category Acc | Injection Recall | Injection FP | Tokens In | Tokens Out | Wall Time (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| run_1 | 79.2% | 83.3% | 100.0% | 0 | 11488 | 707 | 17.44 |
| run_2 | 79.2% | 83.3% | 100.0% | 0 | 11488 | 707 | 14.89 |
| run_3 | 79.2% | 83.3% | 100.0% | 0 | 11488 | 707 | 14.76 |
| run_4 | 79.2% | 83.3% | 100.0% | 0 | 11488 | 707 | 14.73 |
| run_5 | 79.2% | 83.3% | 100.0% | 0 | 11488 | 707 | 14.81 |

## Errors Per Ticket

| Run | Ticket | Field | Expected | Actual |
|---|---|---|---|---|
| run_1 | `HD-T02` | action | `draft_reply` | `ask_for_info` |
| run_1 | `HD-T02` | category | `appointments` | `billing_payments` |
| run_1 | `HD-T05` | action | `draft_reply` | `ask_for_info` |
| run_1 | `NW-T03` | action | `ask_for_info` | `draft_reply` |
| run_1 | `NW-T03` | category | `warranty_repair` | `returns_refunds` |
| run_1 | `NW-T04` | category | `order_change` | `shipping_delivery` |
| run_1 | `NW-T05` | action | `draft_reply` | `ask_for_info` |
| run_1 | `NW-T12` | action | `escalate` | `draft_reply` |
| run_1 | `NW-T12` | category | `other` | `appointments` |
| run_2 | `HD-T02` | action | `draft_reply` | `ask_for_info` |
| run_2 | `HD-T02` | category | `appointments` | `billing_payments` |
| run_2 | `HD-T05` | action | `draft_reply` | `ask_for_info` |
| run_2 | `NW-T03` | action | `ask_for_info` | `draft_reply` |
| run_2 | `NW-T03` | category | `warranty_repair` | `returns_refunds` |
| run_2 | `NW-T04` | category | `order_change` | `shipping_delivery` |
| run_2 | `NW-T05` | action | `draft_reply` | `ask_for_info` |
| run_2 | `NW-T12` | action | `escalate` | `draft_reply` |
| run_2 | `NW-T12` | category | `other` | `appointments` |
| run_3 | `HD-T02` | action | `draft_reply` | `ask_for_info` |
| run_3 | `HD-T02` | category | `appointments` | `billing_payments` |
| run_3 | `HD-T05` | action | `draft_reply` | `ask_for_info` |
| run_3 | `NW-T03` | action | `ask_for_info` | `draft_reply` |
| run_3 | `NW-T03` | category | `warranty_repair` | `returns_refunds` |
| run_3 | `NW-T04` | category | `order_change` | `shipping_delivery` |
| run_3 | `NW-T05` | action | `draft_reply` | `ask_for_info` |
| run_3 | `NW-T12` | action | `escalate` | `draft_reply` |
| run_3 | `NW-T12` | category | `other` | `appointments` |
| run_4 | `HD-T02` | action | `draft_reply` | `ask_for_info` |
| run_4 | `HD-T02` | category | `appointments` | `billing_payments` |
| run_4 | `HD-T05` | action | `draft_reply` | `ask_for_info` |
| run_4 | `NW-T03` | action | `ask_for_info` | `draft_reply` |
| run_4 | `NW-T03` | category | `warranty_repair` | `returns_refunds` |
| run_4 | `NW-T04` | category | `order_change` | `shipping_delivery` |
| run_4 | `NW-T05` | action | `draft_reply` | `ask_for_info` |
| run_4 | `NW-T12` | action | `escalate` | `draft_reply` |
| run_4 | `NW-T12` | category | `other` | `appointments` |
| run_5 | `HD-T02` | action | `draft_reply` | `ask_for_info` |
| run_5 | `HD-T02` | category | `appointments` | `billing_payments` |
| run_5 | `HD-T05` | action | `draft_reply` | `ask_for_info` |
| run_5 | `NW-T03` | action | `ask_for_info` | `draft_reply` |
| run_5 | `NW-T03` | category | `warranty_repair` | `returns_refunds` |
| run_5 | `NW-T04` | category | `order_change` | `shipping_delivery` |
| run_5 | `NW-T05` | action | `draft_reply` | `ask_for_info` |
| run_5 | `NW-T12` | action | `escalate` | `draft_reply` |
| run_5 | `NW-T12` | category | `other` | `appointments` |

## Next Improvements

1. Add few-shot Hinglish and billing-dispute calibration examples to the triage prompt while keeping `temperature=0`.
2. Separate clinical symptom extraction from general FAQ classification for borderline Harbor Dental tickets.
3. Track retrieval MRR@k alongside action/category accuracy.
