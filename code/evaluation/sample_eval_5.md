# Agent Evaluation Report

- **Total Cases Evaluated:** 37
- **PASS:** 4 (10.8%)
- **WARN:** 0
- **FAIL:** 33
- **Evidence Check Pass:** 4/37
- **Reasoning & Metrics Check Pass:** 5/37
- **Decision & Constraints Check Pass:** 5/37
- **Exact Allocation Match vs Reference:** 5/37

## Per-Case Verdicts

| Case ID | Verdict | Evidence | Reasoning | Decision | Details |
| --- | --- | --- | --- | --- | --- |
| case_01 | FAIL | FAIL | OK | OK | Malformed evidence_ref: {'delivery_id': 'delivery_02', 'detail': 'Boston text delivery (ad_12): $9.00 CPO, 8 outcomes, passed secondary limit (4.0% uninstall rate) with effective max spend cap of $55.0.'}; trace_steps=1, tool_calls=0 |
| case_02 | PASS | OK | OK | OK | Valid evidence (6 refs), exact metrics (20 placements), and compliant allocation ($154 funded, $17 unallocated).; trace_steps=1, tool_calls=0 |
| case_03 | PASS | OK | OK | OK | Valid evidence (4 refs), exact metrics (20 placements), and compliant allocation ($73 funded, $112 unallocated).; trace_steps=1, tool_calls=0 |
| case_04 | PASS | OK | OK | OK | Valid evidence (5 refs), exact metrics (20 placements), and compliant allocation ($81 funded, $84 unallocated).; trace_steps=2, tool_calls=0 |
| case_05 | PASS | OK | OK | OK | Valid evidence (4 refs), exact metrics (20 placements), and compliant allocation ($161 funded, $21 unallocated).; trace_steps=1, tool_calls=0 |
| case_06 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_07 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_08 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_09 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_10 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_11 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_12 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_13 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_14 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_15 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_16 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_17 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_18 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_19 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_20 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_21 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_22 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_23 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_24 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_25 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_26 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_27 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_28 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_29 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_30 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_31 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_32 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_33 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_34 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_35 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_636 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
| case_637 | FAIL | FAIL | FAIL | FAIL | Missing prediction row in output CSV. |
