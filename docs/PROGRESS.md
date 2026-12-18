# Progress

**Resume protocol:** read this file, `git log`, `plans/`, `reviews/`, `docs/DECISIONS.md`.

## Current phase: P2 — Review flow (T21 done; T22 independent review pending)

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
