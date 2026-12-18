# P2 T20 review (zoro, Opus): Sonnet-written P2 code

Reviewer: zoro · 2026-12-18 · branch `v2/verified-lab-intelligence` · base `32a86e4`

Scope (plans/P2.md T20): T02 (judge tightenings), T04 (layout capture), T05 (tokenizer trace, column-parser
geometry), T06 (S5 floor, specimen), T07 (rows), T08 (rules), T09 (extract, legacy urine), T10 (scoring), T12
(workers, dispatch), T14 (PDF/QR provenance), T15 (concurrency tests), T16 (legacy and e2e test rewrites), T17
(`extracted_rows` adapter, `confirmed_v1` scorer, re-baseline #2). T03, T11, T13, T18 and T19 are mine and are not
reviewed here; where a defect in reviewed code surfaces through one of my modules, the fix touches both.

Read against plans/P2.md (sections 1-15), docs/PRD.md (E1, E7, section 3, S1-S11, Appendix E),
docs/DECISIONS.md (P2 sections) and reviews/P1.md. No heldout file was read (`eval/corpus/heldout/`,
`tools/eval/layouts/heldout/`, `tests/heldout/`); only aggregate eval output was looked at.

## Summary

| Severity | Count | Fixed here | Open |
|---|---|---|---|
| HIGH | 2 | 2 | 0 |
| MED | 3 | 3 | 0 |
| LOW | 8 | 5 | 3 (logged in DECISIONS) |

Every HIGH and MED fix has a test whose expectation is clinical or hand-derived (stated in the test). H1 changes
what the extractor flags, so the CI baseline is re-cut under the plan 9.5 honesty rules (section "Re-baseline"
below).

S1 hunt (no finding): no path in the reviewed code lets an unconfirmed value reach a score, alert, summary,
sign-off, QR, PDF or history. `extract_report` returns rows only (EX-08 spies: no model, RAG or KB call); the
extraction task returns counts; `score_confirmed_rows` is reached only from the scoring task and the test/eval
composition (S1-ST-02); model text, entities, urine patterns and the KB query are rebuilt from confirmed rows
(SR-05); the QR payload passes provenance ids but never `source_text`/`source_bbox`; the PDF reads only the gated
result.

---

## HIGH

### H1 · OCR rows rebuilt from separate lines are never flagged NR-REASSEMBLED (S2, FR-1.3)

- **Where.** `app/services/review/rules.py:123`:
  `if ctx.line_count >= 2 and ctx.origin == "text": found["NR-REASSEMBLED"] = ...`
- **Contract.** PRD FR-1.3 lists "row produced by the column parser or by reassembly of a split row" as a minimum
  trigger; plan 6.6 #13 is "row built from >= 2 physical lines" with no origin restriction. On a scan or photo each
  OCR line group is a physical line, and `reassemble_cells` joins a name group with the value/unit/range groups
  below it exactly as it does for native text.
- **Reproduced.** `review_verdict(K 4.2 mmol/L 3.5-5.1 scored, RowContext(origin="ocr", ocr_min_conf=0.97,
  line_count=2)).codes == []`, while the same row with `origin="text"` gives `["NR-REASSEMBLED"]`. Rendering the
  golden D071 page as a photo with seed 11 shows the failure mode: name and value cells from different printed
  lines are paired ("Calcium 117 mmol/L", which is the sodium value). There every row happened to carry another
  code; with token confidence >= 0.90 and a plausible value nothing would.
- **Failure.** A mispaired OCR row (name of one test, value of another) with confident tokens and an in-range
  value is not needs_review: it is accepted implicitly at Confirm and scored silently (M1, S2).
- **Fix.** Flag every row built from >= 2 physical lines, whatever its origin (column, CSV, legacy and manual rows
  carry no line ids, so in practice this adds OCR rows). Confidence is unchanged (OCR keeps its minimum token
  confidence, plan 6.4). Test: `tests/test_review_rules.py::test_rr15b_ocr_row_rebuilt_from_two_lines_is_reassembled`.

### H2 · A unit-less count added or converted by the clinician is scored on an assumed unit (S6)

- **Where.** `app/services/review/rows.py:279-288` (`acceptance_errors` requires a unit only when the
  extraction-time codes contain NR-UNIT); `app/services/review/store.py:797-844` (`add_manual_row`, mine, never
  runs the acceptance rules). A converted unread line keeps `review_codes == ["NR-UNREAD"]`, so the rule never
  fires for it either.
- **Reproduced.** The engine on a confirmed `Total Leucocyte Count 7.2`, no unit, no range, male 45:
  `CRITICAL_LOW`, unit `/µL`, note "unit not printed; assumed /µL", alert "Severe leukopenia - high infection
  risk". Clinically 7.2 with no unit is a normal WBC in x10^3/µL and an impossible one in /µL (plan RR-03).
- **Failure.** "Add a missed result" with name Total Leucocyte Count, value 7.2, no unit, specimen blood is
  accepted (201) and Confirm raises a false critical alert built on an assumed unit: the exact case S6 forbids.
  Converting an unread line the same way is accepted too.
- **Fix.** `acceptance_errors` asks for a unit whenever a numeric row's analyte needs one
  (`rules.requires_unit(row.analyte_key)`, the same predicate NR-UNIT uses), not only when the extractor said so;
  `add_manual_row` runs the acceptance rules before inserting. For an unedited extracted row this is the same rule
  as before (NR-UNIT fires on exactly that predicate), so nothing the extractor shows changes. Tests:
  `tests/test_review_rows.py::test_rw13b_*` (rule) and
  `tests/test_extraction_review.py::test_h2_unitless_count_cannot_be_added_or_converted_without_a_unit` (routes).

## MED

### M1 · A typed "6.9 mmol/L" becomes a qualitative word; a critical K edit raises no alert

- **Where.** `app/services/review/rows.py:157-158` (`parse_value_input`: anything with a letter is a text result).
- **Reproduced.** `parse_value_input("6.9 mmol/L")` gives `text_value="6.9 mmol/L"`, `value_num=None`; scoring the
  K row edited that way gives flag `UNKNOWN`, `critical_alerts == []`, headline `unknown`.
- **Failure.** A clinician who corrects K from 4.2 to "6.9 mmol/L" (or "6.9 H") confirms a value above the
  6.0-6.5 guard band and gets no critical banner: AC-1.3's own scenario, one keystroke away.
- **Fix.** A result that starts with a number and continues with other text is refused, 422 `INVALID_VALUE`
  ("Enter the number only; put the unit in the Unit field and the flag in the Flag field"). Ranges ("2-3") and
  titres ("1:160") keep their forms. The legacy urine reader already catches the refusal and keeps the text as
  read, so extraction is unchanged. Test: `tests/test_review_rows.py::test_rw08b_*`.

### M2 · A `.csv` that is not delimited shows each row with the previous line as its source (S9)

- **Where.** `app/services/review/extract.py:216-219, 230-233`. Line ids from the structured CSV path are 1-based
  file lines (`@row=N`); a `.csv` without a consistent delimiter goes through the plain-text parser, whose ids are
  0-based indexes into the raw text, but both are read as `csv_lines[i - 1]`.
- **Reproduced.** File `Laboratory Report 2026` / `Haemoglobin 14.2 g/dL 13.0 - 17.0` / `Serum Potassium 6.9
  mmol/L 3.5 - 5.1`: Hb's `source_text` is the title line and K's is the Hb line.
- **Failure.** On a CSV job the Review screen shows `source_text` instead of a page image, so the clinician checks
  K 6.9 against the haemoglobin line; the confirmed result and PDF carry the wrong provenance.
- **Fix.** File lines only for the structured parse; otherwise the raw text's physical lines by id. Test:
  `tests/test_review_extract.py::test_m2_plain_text_csv_rows_keep_their_own_line`.

### M3 · A scoring crash writes a full traceback to the log (plan hard rule 7, S10)

- **Where.** `app/services/review/scoring.py:150` (`traceback.format_exc()`); also `app/pipeline.py:263`
  (`_run_ocr_safe`, changed in T09, logs the upload path and the exception text: LOW-8, fixed with it).
- **Failure.** Exception messages carry values (a `ValueError` quoting a cell, a `KeyError` naming an analyte) and
  file paths; plan hard rule 7 allows job ids and counts only in logs written by P2 code.
- **Fix.** Log the exception class and the code location (module and line of the innermost frame), never the
  message. Test: `tests/test_review_scoring.py::test_m3_scoring_crash_logs_no_exception_text`.

## LOW

| ID | Where | Failure | Status |
|---|---|---|---|
| L1 | `scoring.py:71` | `float(confidence or 1.0)`: a row read at confidence 0.0 is reported as 1.0 (100 %) in the result and PDF (FR-7.1, S9). | Fixed; test `test_l1_zero_confidence_is_kept`. |
| L2 | `extract.py:107-113` | A row on an OCR page whose lines got no geometry is given origin `text`, so its confidence reads 1.0 and NR-OCR cannot fire (NR-NOLOCATE still flags it). | Fixed: origin from the physical lines' page method; test `test_l2_unlocated_row_on_an_ocr_page_is_ocr`. |
| L3 | `rules.py:136-140` | NR-WARNING is dropped whenever any "explained" code fires, even for an unrelated warning, and only the first warning text is used. needs_review is unaffected; the reason is incomplete. | Open (reason text only; logged). |
| L4 | `pipeline_tasks.py:86-98`, `extract.py:148-154` | `extract_report` swallows every exception, so a transient extraction error fails the job at once; the task's three retries never run for extraction. The clinician re-uploads. | Open (logged; retrying deterministic failures only delays them). |
| L5 | `pdf_report.py:178-180` | "CSV row N" is the extracted-row ordinal plus one, not the file line (declared in DECISIONS T14); reads like a file row number. | Open (wording; logged). |
| L6 | `tests/test_s1_static.py:126-131` | S1-ST-01 scans `api`, `routes`, `workers`, `services` and `main.py` only; `app/core`, `db`, `rag`, `ml`, `utils`, `schemas`, `models` and `image_pipeline` could call the composition unseen. | Fixed: every module under `app/` except `app/pipeline.py`. |
| L7 | `rows.py:157-159` | Dipstick grades "1+" ... "4+", "+" ... "++++" are refused (INVALID_VALUE), so a clinician cannot type a common urine result. | Fixed with M1; test `test_rw08c_dipstick_grades_are_text`. |
| L8 | `pipeline.py:263` | `_run_ocr_safe` logs the file path and exception text. | Fixed with M3. |

## Questions the brief asked me to decide

- **T09 AC-1.6 validity floor `min(10, numeric rows)`, at least 5.** Not vacuous. D071 prints 5 numeric results
  (all on page 1); the floor demands all 5 match, which is stricter than "10 of 34" on D043/D203 (those stay at 10).
  Each matched row is then checked against generator geometry.
- **D071 photo seed 11 -> 5.** Justified. I re-ran seed 11: 9 rows, every one needs_review (codes include
  NR-OCR, NR-UNKNOWN-TEST, NR-CRITICAL), with names and values from different printed lines. That is extraction
  accuracy (M3, P3) and it is not silent; a provenance check needs correctly paired rows to mean anything. With
  seed 5 all 5 numeric rows match within ±4 px. H1 closes the one way such mispairing could become silent.
- **T13 note: `build_manual_row` treats explicit None bounds as "no bound".** No skew. `confirmed_v1` passes the
  GT's effective range as numbers, which is what the Review screen sends (it never sends range text, T18); for a
  GT row without an effective range (sex-hidden, interpretive) both the eval and the product score it with no
  numeric range. Nothing is credited that the product would not do.
- **T02 judge changes.** All tighten. Geometry only removes coverage (and only when both sides have it); the zero
  tolerance set is a floor a config can extend but never shrink; M4_post is gated with the M4 target; P-BOX is a
  diagnostic outside the heldout whitelist. Unread-line coverage still has the two-rows-per-line cap.
- **T17 honesty check.** Re-derived from the two committed baselines (`e1a34c9`, `8844011`): equal jobs and GT
  denominators; M1 numerator 0=0, 417->318, 159->81, 270->196, 74=74 (csv, native, scan, photo, rot90); M2 4=4,
  25->26, 11=11, 7=7, 0=0; M4_post 0 everywhere. The simulated clinician (`review_sim.py`) is unchanged.
- **Heldout hygiene.** The adapter runs heldout in v0's quiet mode (EV-09); nothing per-report is written.

## Tests reviewed for vacuity (no finding)

RR-01..RR-27 state clinical derivations (Table C zones, registry preconditions asserted first); SR-01..SR-09 use
Table C values; EX-*, TK-*, LY-*, SP-*, RW-* compare against oracles or hand-made inputs; WK-* assert state, not
outputs; SC-01..SC-03 count 201/409 against a real two-worker uvicorn; EV-03 and EV-08 are hand-built jobs. The
T16 changes to `tests/test_e2e.py` keep every assertion and add two clinical ones.

## Re-baseline

H1 changes what the extractor flags, so `eval/baseline.json` was re-recorded (CI profile, test split, judge digest
unchanged) after the honesty check of plan 9.5, by counts against the T17 baseline:

| Rendering | jobs | ext_rows | M1 | M2 | M2_post | M7 |
|---|---|---|---|---|---|---|
| csv | 4 = 4 | 105 = 105 | 0 = 0 | 4 = 4 | 4 = 4 | 13 = 13 |
| native | 76 = 76 | 2000 = 2000 | 318 = 318 | 26 = 26 | 23 = 23 | 2172 = 2172 |
| scan | 20 = 20 | 473 = 473 | 81 = 81 | 11 = 11 | 10 = 10 | 385 = 385 |
| photo | 33 = 33 | 415 = 415 | 196 -> 194 | 7 = 7 | 6 = 6 | 438 -> 440 |
| rot90 | 4 = 4 | 9 = 9 | 74 = 74 | 0 = 0 | 0 = 0 | 15 = 15 |

GT denominators equal everywhere; M3, M4, M4_post, M5 and M6 unchanged. On photo the M1 "wrong" component falls
21 -> 19: two photo rows that were misread and would have been accepted silently are now flagged by H1. Details and
the reasons in docs/DECISIONS.md ("P2 T20").
