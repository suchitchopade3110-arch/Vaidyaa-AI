# Progress

**Resume protocol:** read this file, `git log`, `plans/`, `reviews/`, `docs/DECISIONS.md`.

## Current phase: P3 — Engine + audit (planning). P2 closed 2026-12-18.

Plan: `plans/P2.md` (nami). Gate: plan §13 (G1–G8). Task state (T-numbers from plan §11):

| Task | Owner | State |
|---|---|---|
| T01 scaffolding | usopp | done (`0075886`) |
| T02 judge tightenings, re-baseline #1 | sanji | done |
| T03 migration and ORM (MG-01…MG-06) | zoro | done |
| T04 layout capture (LY-01…LY-06) | sanji | done |
| T05 tokenizer trace and column geometry (TK-01…TK-04) | sanji | done |
| T06 S5 floor and specimen (SP-01…SP-07) | sanji | done |
| T07 `rows.py` (RW-01…RW-14) | sanji | done |
| T08 `rules.py` (RR-01…RR-27) | sanji | done |
| T09 `extract.py` and legacy urine (EX-01…EX-08, AC-1.6) | sanji | done |
| T10 `scoring.py` and composition (SR-01…SR-10) | sanji | done |
| T11 store, S1 gate, read-path gating | zoro | done |
| T12 workers and dispatch seam (WK-01…WK-08) | sanji | done |
| T13 review API and upload route (AC-1.1…AC-1.7, S9) | zoro | done |
| T14 PDF provenance and QR pass-through (PV-07, S9-1) | sanji | done |
| T15 FR-9.1 concurrency tests (SC-01…SC-03) | sanji | done |
| T16 legacy RAG tests and e2e test rewrite | sanji | done |
| T17 `extracted_rows` and `confirmed_v1`, re-baseline #2 | sanji | done |
| T18 review UI, analyzer phases, dashboard queue | zoro | done |
| T19 Playwright harness (UI-01…UI-06, AC-1.8) | zoro | done (11 passed locally) |
| T20 zoro review of Sonnet code (`reviews/P2-zoro.md`) | zoro | done |
| T21 docs (README review flow, eval README, PROGRESS) | usopp | done (this commit) |
| T22 independent review (`reviews/P2.md`) and gate re-run | reviewer | pending |

Still open for the phase gate: the phase-end `make eval-full` (`eval/report.md`, `eval/metrics.json`) runs after T22
fixes; the heldout aggregates for M1 and M2 are recorded then.

## Latest numbers

- **Tests:** 2117 passed, 1 xfailed.
- **E2E UI (AC-1.8, plan §13 G1 evidence):** `REQUIRE_E2E_UI=1 pytest tests/e2e_ui` on the `scripts/dev_up.sh` stack:
  11 passed in about 55 s. Google Chrome for Testing 153.0.8010.12 (system Chrome), Playwright 1.66.0, Python 3.11.18,
  viewports 1280 × 900 and 360 × 740.
- **Review of Sonnet-written P2 code (`reviews/P2-zoro.md`):** 2 HIGH, 3 MED, 8 LOW. All HIGH and MED fixed with
  tests. LOW L1, L2, L6, L7 and L8 fixed; L3, L4 and L5 open and logged in DECISIONS (P2 T20).
- **Eval, P2 test split** (`eval/baseline.json`; CI profile; adapter `extracted_rows` 1, scorer `confirmed_v1` 1;
  per rendering, numerator/denominator and rate). M1 silent errors: lower is better. M2 and M2_post: higher is
  better. M7 review burden: a count of flagged rows over rows and unread items.

| Rendering | Jobs | M1 | M2 | M2_post | M3 | M4 | M4_post | M5 | M6 | M7 |
|---|---|---|---|---|---|---|---|---|---|---|
| native | 76 | 318/2014 (15.79%) | 26/37 (70.27%) | 23/37 (62.16%) | 1196/2318 (51.60%) | 3/2014 (0.15%) | 0/2014 (0.00%) | 63/76 (82.89%) | 0/15 (0.00%) | 2172/2308 (94.11%) |
| csv | 4 | 0/104 (0.00%) | 4/4 (100.00%) | 4/4 (100.00%) | 97/105 (92.38%) | 0/104 (0.00%) | 0/104 (0.00%) | 4/4 (100.00%) | 0/0 | 13/105 (12.38%) |
| scan | 20 | 81/544 (14.89%) | 11/12 (91.67%) | 10/12 (83.33%) | 223/576 (38.72%) | 3/544 (0.55%) | 0/544 (0.00%) | 19/20 (95.00%) | 0/4 (0.00%) | 385/547 (70.38%) |
| photo | 33 | 194/544 (35.66%) | 7/12 (58.33%) | 6/12 (50.00%) | 140/607 (23.06%) | 7/544 (1.29%) | 0/544 (0.00%) | 25/33 (75.76%) | 1/9 (11.11%) | 440/520 (84.62%) |
| rot90 | 4 | 74/146 (50.68%) | 0/5 (0.00%) | 0/5 (0.00%) | 0/155 (0.00%) | 0/146 (0.00%) | 0/146 (0.00%) | 0/4 (0.00%) | 0/0 | 15/15 (100.00%) |

- Targets are not gated in P2 (`mode` stays `ratchet`); the gap to targets is recorded as measured. M6 and M7 are
  expected to move with review semantics (plan §9.5, DECISIONS P2 T17).

## Previous phases

- **P1 closed 2026-11-22:** independent review 6.0/10 (0 HIGH, 6 MED, 7 LOW), all MED fixed with tests; full suite
  1770 passed/1 xfailed at that time; `app/` unchanged in P1. Full run (`eval/report.md`): test M1 20.71%, M2 67.57%,
  M2_post 62.16%; heldout M1 26.28%, M2 64.44% (aggregate).
- **P0 (baseline):** ruff clean, 1216 pytest passed, E2E 31 passed / 1 xfailed. Draft PR #33.

## Environment notes (container restarts drop services)

After any restart run `scripts/dev_up.sh` (Postgres, Redis, API, Celery). X-ray weights live in `~/.torchxrayvision`
and may need re-fetching (`HF_HUB_OFFLINE=0`, see DECISIONS).

## P2 close-out (2026-12-18)
- Independent review `reviews/P2.md`: 7.5/10 (1 HIGH F2, 1 MED F1, 6 LOW). F1-F8 all fixed with tests (F2 as a review-only critical table; engine limits remain P3). Zoro's own review: `reviews/P2-zoro.md`.
- Gate: ruff clean; full suite 2400+ passed, 1 xfailed; `REQUIRE_E2E_UI=1 pytest tests/e2e_ui` 13 passed (AC-1.8); eval ratchet PASS; `eval/report.md` + `eval/metrics.json` = full-profile run (dev+test+heldout aggregate) at `extracted_rows` / `confirmed_v1`.
- Full-run headline (native; M1 target <=0.5%, M2 =100%): dev M1 18.46% M2 81.19%; test M1 15.79% M2 70.27%; heldout M1 18.30% M2 71.11% (aggregate). M7 review burden ~94% (P3 tuning target). rot90 M2 0%.
- Known P3 inputs: engine has no critical limits for Hb-high, pCO2, pO2, HCO3 (M2_post < M2); rows never read (omissions) are the dominant M2 misses; photo/rot90 accuracy; INR limit.
- Deferred: stuck-job sweep scheduling (no Celery beat; P6); NR-WARNING reason drop (L3); extraction retries (L4); PDF "CSV row N" (L5).

## P3 progress (plans/P3.md section 8; last green task first)

| Task | State |
|---|---|
| T01 scaffolding, T02 eval detail/audit/re-baseline #0, T03 Appendix A xfails | done |
| T04 visual lines for native and OCR pages | done: the T04 commit measured 3622 correct / 421 omissions (the wholesale column parser still read some layouts; done-when >= 4100 / <= 400 not met there); the E1 setting (T04 tree without the column parser) 4214 / 301, re-verified by zoro at T08; met by the product at T05 (5382 / 260). M11 (real OCR, T08): native p95 7.2 s |
| T05 table model | done: dev native 5382 correct (>= 5300), M1 4.28 % |
| T06 column cross-check | done: dev NR-COLUMN 1.4 % of pairs (<= 2 %) |
| T07 admin/interpretive/invented-row/completeness | done (safety done-whens met; uncovered omissions 3.5 % vs 0.5 % recorded: G04 forms, G10 titres) |
| Iteration 1 ratchet | passed and moved forward (see DECISIONS T07) |
| T08 zoro review of T04-T07 (`reviews/P3-zoro.md` I1) | done: HIGH 6, MED 7, LOW 4; all HIGH/MED and L1-L3 fixed with tests (L4 open); dev native M1 266 -> 216, test ratchet PASS (native M1 82 -> 65, scan 82 -> 76, photo 193 -> 189), ratcheted forward (DECISIONS T08) |
| T09 critical limits, 37 registry keys, specimen variants, titres, info kinds, name normalisation, FR-2.9 | done: dev native M1 216 -> 172 of 6192 (T09+T10 together; 2 wrong, 0 invented, 170 omitted = G04 forms), M3 84.5 -> 90.3 %, M5 87.7 -> 92.5 %, M5-oracle 93.8 -> 98.7 % (225/227 after the mg/g fix: 2 residual = reports whose only abnormalities are titres with no printed cut-off, honest UNKNOWN), NR-UNKNOWN-TEST on 28 of 6022 matched pairs (0.47 %, done-when <= 0.5 %), M6 8.5 -> 31.9 %, M7 27.5 -> 20.6 %; DECISIONS T09 |
| T10 units, unit-invariant critical rule, unit-candidate NR-CRITICAL | done: dev native M4 17 -> 0 of 6192 (0.27 -> 0.00 %, done-when <= 0.1 %); property test PR-02 green; DECISIONS T10 |
| T11 ranges and flags (effective range, partial options, flag cells, one-sided + printed flag) | done: dev native wrong pairs 2 -> 0 (silent `range` pairs 0 of 6192, done-when <= 0.1 %), M1 172 -> 170 (all omissions: G04 forms, T12), M3 90.3 -> 91.6 %, M5 92.5 -> 93.0 %; DECISIONS T11 |
