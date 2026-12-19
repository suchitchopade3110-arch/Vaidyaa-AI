# P3 — zoro review of Sonnet-written code

## I1 — Iteration 1 (T04–T07: visual lines, table model, column cross-check, admin / interpretive / invented-row / completeness)

Reviewer: zoro (Opus) · 2026-12-19 · range `a503fdd..bc86cbe` (`git diff 12906e9 HEAD`) · inputs: plans/P3.md §0, §4.1–4.4,
§6.4, §7, §8, §9.4; docs/PRD.md E2, Appendix A, S1–S11, Appendix E; DECISIONS P3 T02–T07; PROGRESS P3 table.

Method: read the code against the plan and PRD; reproduced every finding below with a fictional fixture through the product's
own `extract_report` (reportlab PDF, OCR stubbed as in `p3_offline`) or `parse_lab_text_traced`, and compared with the
pre-review base `12906e9` in a separate worktree; dev-only evidence from the T07 dumps (`eval/failures/dev_img_a` vs
`dev_img_b`) and from a dev native structural count (text layer only). No heldout file was opened; the test split was not
inspected per report.

Severity (PRD Appendix A scale): HIGH = a value (possibly critical) can be lost or wrong without a review flag; MED = wrong
value/unit/flag that is flagged, a needless review burden, an S2/S5 gap with a narrow trigger, or a test whose expectation is
derived from the code; LOW = hygiene, provenance precision, documentation.

### Findings

| ID | Sev | Where | Failure (reproduced) | Fix |
|---|---|---|---|---|
| I1-H1 | HIGH | `app/services/lab_engine/table.py:488` (`parts += pd.other.get(OTHER, [])`) | A Remarks / Comment / Interpretation column (role OTHER) is appended to the row's logical line; prose words in it ("Sample is haemolysed", "Repeat if clinically indicated", "Interpretation: …") make the whole line prose, so the row is neither a row nor an unread line. Fixture: header `Test / Result / Unit / Reference Range / Remarks`, `Potassium 6.9 mmol/L 3.5-5.1 Sample is haemolysed` → **no row, no unread line**; the report shows only the Sodium row (headline normal). Base `12906e9`: K 6.9 CRITICAL_HIGH + NR-CRITICAL. The plan's row output (§4.2 rule 8) has no OTHER part. No dev/test family prints such a column, so the corpus never saw it. | OTHER cells never enter the logical line; they are kept in `RowFacts.cells["other"]`. |
| I1-H2 | HIGH | `app/services/lab_engine/tokenizer.py:292-305` (`_PROSE_PHRASE` searched anywhere in the line) | "S/Co", "cut-off index" and "Interpretation:" anywhere on a line make it prose. `Anti HCV 12.5 S/Co < 1.0` (S/Co is the unit of an index result), `HBsAg Reactive S/Co 28.4`, `HIV 1/2 Antibody Reactive Cut-off index 12.0`, `Glucose Fasting 250 mg/dL 70 - 100 Interpretation: diabetic` → no row, no unread line (base: all four were rows). A reactive serology vanishes silently (wrong headline). | Index words (S/Co, COI, cut-off index) count only at the start of a line (the "S/Co 28.4" index line of A-N10); the other phrases only in the line's lead (before its first value). A-N10 stays green. |
| I1-H3 | HIGH | `app/services/lab_engine/admin_lines.py:21` (`_TOLLFREE`), `:92`, `:111-119` (weak address rules) | The weak rules accept a result line of a test the registry does not know: `Total Count   55000` (a WBC count written the Indian way; 55 000/µL is critical) and `Reticulocytes 125000` → "address" (words + 5-6 digits); `180000   /cumm   150000 - 450000` (a platelet value line) → "tollfree" (`1800` + 2 digits). Administrative lines are neither rows nor unread lines, so the value disappears; at base each was an unread line. | Toll-free needs a full toll-free number (1800 + at least 6 more digits). Address rules are judged on one printed cell (a line with column breaks goes cell by cell); inside an active table only a street word with a house number AND a PIN/ZIP counts (a lab-code footnote), the bare city + PIN, "City, ST ZIP" and street + leading-number rules are off there. |
| I1-H4 | HIGH | `app/services/lab_engine/tokenizer.py:1424` (completeness exemption) | The completeness sweep exempts a line that contains any `HEADER_LIKE` / `STRONG_DEMOGRAPHIC` word anywhere. `pg` (picograms: MCH, vitamin B12, folate) is in `HEADER_LIKE`; "test", "lab", "specimen", "date" also exempt result lines. `MCH   .33.2 H   27.0-32.0   pg` → nothing. **Dev evidence (T07 dumps `dev_img_a` → `dev_img_b`):** of the 8 omitted GT rows that lost their unread-line cover, 7 lost the cover of their **own printed line**: scan D117 MCH (`MCH .33.2 H 27.0-32.0 pg 01`), scan D173 MCHC, photo D038 creatinine and T4, D177 T4, D187 TIBC and folate (lines starting with the OCR'd header word "Test"); only rot90 D145 was a garbage line. | A header/demographic word exempts a line only when it carries no real unit (the column-header words Unit/Units/UOM are not units) and no range; prose is judged on the line's lead (before its first value), so a prose word after the value no longer exempts it. |
| I1-H5 | HIGH | `app/services/lab_engine/table.py:552-561` (`consumed = consumed or handled`) | On a two-panel line, when one panel's cells make a row and the other panel's cells are neither an anchor nor a continuation (a value whose name wrapped onto the line above, or an OCR merge), the second panel's cells are silently discarded. Fixture: two panels, left `""  6.9  pg` beside right `Chloride 101 mmol/L` → Chloride read, the 6.9 pg value gone, no unread line. | Every unconsumed panel is handed to the tokenizer as its own line; a line or panel inside a table with a value under a value column that reads as nothing is an unread line. |
| I1-H6 | HIGH | `app/services/lab_engine/table.py:589-592` (resumption after a heading) | Found while reading the dev certainty audit (T05 had logged 47+ released wrong G07 `flag` pairs, "cause not yet found"): after a section heading the plan revives the previous header when the cells align (`aligns(line, carry)`), even when the new section prints its own header that names **no** result column. Dev G07 "ADDITIONAL RESULTS" (`Test / Unit / Reference`, then `TSH 3.63 3.32 3.63 µIU/mL 0.35-4.94`) is read with the main table's `Current / 21/08 / 04/07` roles: 3.63 is shown as the current value with no code. GT marks these rows AMB_UNLABELLED_MULTIVALUE (flag UNKNOWN, needs review); 50 of the 52 released wrong native pairs on dev are this class. Plan §4.2 rule 3 ends a header's scope at the next header and only lets a following *page* continue a table. | A printed header line without a result column ends the scope and forgets the carried header: its rows are unlabelled (every candidate, NR-MULTI). |
| I1-M1 | MED | `app/services/lab_engine/table.py:369-381`, `:608-610` | (a) A fuzzy header decides the value silently: `Test / Prev1ous / Curent` with Hb 14.8 / 13.9 → 13.9 NORMAL, no review code (FR-2.10: warn on every candidate; plan §4.2 rule 6 and §6.3: fuzzy choice → NR-MULTI). Before T05 such a row was NR-MULTI. (b) An unresolved column order (dd/mm vs mm/dd disagree) with one value present silently takes that value, which may be the older column's (plan rule 6: never borrow an older value). | Rows whose value was chosen by a fuzzy header or whose order is unresolved carry `ambiguity` (NR-MULTI, the value is still scored) and a warning naming every printed candidate. |
| I1-M2 | MED | `app/services/lab_engine/table.py:41` (METHOD vocabulary holds `specimen`, `sample`) | S5: a Specimen / Sample column is dropped like a method column, so `Glucose   Urine   1000   mg/dL` is serum glucose (CRITICAL_HIGH, "diabetic"-class critical on urine) and `Sodium   Urine   140   mmol/L` (no printed range) is NORMAL against the serum registry range with no code. Base read the specimen word into the name (unknown test, reviewed). | The specimen cell is carried into the row's section evidence, so `specimen.assign_specimens` and the S5 floor see "urine"/"serum". |
| I1-M3 | MED | `app/services/lab_engine/table.py:482` | The header unit (`Result (x10^3/uL)`) is not applied when the row has a flag cell, because the check looks for letters in the value **and flag** parts: WBC 14.2 H → unit None, NR-UNIT + NR-COLUMN; Platelets on the next row (no flag) gets the unit. | Look for a printed unit in the value cell only. |
| I1-M4 | MED | `app/services/lab_engine/table.py:55-64`, `:644-651` | Identity-changing qualifiers printed on the line under the name are lost: `direct`/`indirect` are method words (a "Direct" line under "Bilirubin" is dropped as a method: bilirubin_total, flagged today only by NR-REASSEMBLED, which T14 is planned to release for method continuations); "Ionized", "(Fasting)", "Free", "Total" are not continuations at all, so `Calcium` / `Ionized` is read as total calcium. The plan's `name` continuation (§4.2 rule 5) is not implemented. | A name-only line made only of identity qualifiers (plan §4.6.3 list) joins the row's name as a `name` continuation (NR-REASSEMBLED keeps firing). Dev native has no such line (counted), so dev is unchanged. |
| I1-M5 | MED | `tests/test_review_tokenizer_trace.py:119-128` (TK-01 golden) | The pre-P2 oracle is run on the text **filtered by the product's own `classify_admin_line`**, so a result line the classifier wrongly calls administrative disappears from both sides and the test still passes (it passed with I1-H3). | Oracle on the full text; rows identical; the unread lines are the oracle's minus a hand-listed set of footer lines per sample. |
| I1-M6 | MED | `tests/test_lab_engine.py:2566-2590` (PR-01) | The completeness property exempts every line the product's own `classify_admin_line`, `_is_prose`, `_tail_is_interpretive` and the HEADER_LIKE/DEMOGRAPHIC sets name: circular; it was green with I1-H1…H5. | Add hand-built completeness cases whose expectation is clinical (each line is a result: it must be a row or an unread line), independent of the product's classifiers. |
| I1-M7 | MED | `docs/DECISIONS.md` (T07 ratchet line) | Honesty rule 9: the scan M1 +1 is explained as "an unread line that had covered an omitted row by accident". On dev that is false for 7 of 8 cases (I1-H4): genuine covers of the rows' own lines were lost. | Fix I1-H4, re-measure, correct the DECISIONS record. |
| I1-L1 | LOW | `docs/PROGRESS.md:84`, `docs/DECISIONS.md` T04 | T04's done-when is reported with the "E1-equivalent" number of a scratch runner; the T04 commit itself measured 3622 / 421 (not met). Re-verified by zoro: the T04 tree with only the wholesale column parser switched off gives exactly 4214 correct, 301 omissions, 244 inventions, M1 4.89 %, M3 65.48 % (dev native, 227 jobs) — the number is real; the done-when was met by the product at T05 (5382 / 260). | Correct the PROGRESS wording. |
| I1-L2 | LOW | `tests/test_admin_lines.py`, `admin_lines.py:93-94` comments | Tests and comments copy generator identity strings (Banyan Path, Kingfisher Way, Foxglove Court, "Springfield, CA 69261", Windermere Diagnostics). Decision on the leakage question: the product **rules** are generic structure (label + digit count, toll-free shape, page x of y, street suffix + house number, PIN/ZIP/postcode shapes, e-mail/URL, signature and demographic labels, index lines) and generic vocabulary (USPS / Royal Mail street suffixes); validating them against dev GT decoy texts is dev evidence, not leakage. No lab name, street, city or phone prefix of the generator is in a rule. The test strings, however, pin the corpus rather than the rule. | Replace them with independent fictional strings and add address forms the generator never prints. |
| I1-L3 | LOW | `app/services/lab_engine/table.py:279-283` | `assign_cells` stops after 60 iterations and silently ignores the remaining cells of the line. | When the cap is hit the row records `column_doubt` (NR-COLUMN) and the rest is assigned by the left-edge rule. |
| I1-L4 | LOW | `app/services/review/extract.py` (`layout.locate`) with `table.py` panels | A panel row's source text and bbox span both panels ("Haemoglobin 13.9 g/dL Sodium 139 mmol/L" is the source of the Haemoglobin row). AC-1.6 holds (vertical band); horizontal provenance is imprecise. | Open (P3 T14 evidence plumbing: the panel's x-span is known in `RowFacts`). |

### Checked and accepted (no finding)

- **S1** untouched: no scorer, flag or summary path changed; the preliminary pass still feeds only review triggers.
- **HA-02 allowing origin `column`**: a column row only stands in for an unread table row and always carries NR-COLUMN (origin
  rule in `rules.review_verdict`); the test still asserts the native text layer on every page. Acceptable.
- **T04 "E1 setting" measurement**: reproduced exactly (I1-L1).
- **Judge**: no `tools/eval` file changed in the range; the judge digest is unchanged.
- **M11**: real OCR (no eval cache), 12 two-page dev native PDFs, one thread: p50 6.11 s, p95 7.18 s, max 8.78 s (target 15 s); after the T08 fixes p50 6.46 s, p95 7.33 s, max 9.29 s.
- **AC-1.6 / provenance**: physical line = visual line is exact when page text and layout agree (always, by construction);
  `align_native_lines` stays the fallback; rotated native pages group in the unrotated frame and map boxes to the displayed page.
- **Column cross-check**: the column reader reads the same cells strictly by header band; it cannot catch a cell the header
  geometry misassigns (inherent, by design); disagreement keeps the text reading and sets NR-COLUMN.

### Counts

HIGH 6, MED 7, LOW 4 (I1-H6 was found while the fixes were measured, from the dev certainty audit).

### Fix status (T08)

| ID | Status | Test (expectation clinical or hand-derived) |
|---|---|---|
| I1-H1 | fixed `table.py` (OTHER cells kept in facts, never in the logical line) | ZR-01: K 6.9 with a remark is CRITICAL_HIGH + NR-CRITICAL, headline critical |
| I1-H2 | fixed `tokenizer.py` (`_lead`, `_INDEX_START`); `admin_lines.py` (a result word vetoes the cell-wise rule) | ZR-02 (4 result lines read; the index and note lines stay out) |
| I1-H3 | fixed `admin_lines.py` (toll-free number shape; weak rules on one cell, off inside a table except street + PIN/ZIP) | ZR-03 (unregistered counts are never administrative; real footers keep their kind, incl. forms the corpus never prints) |
| I1-H4 | fixed `tokenizer._needs_unread` (exemption only without a real unit or range; prose judged on the lead) | ZR-04, ZR-10 |
| I1-H5 | fixed `table.plan` (unconsumed panels are their own lines; `value_orphan`) | ZR-05 (plan and end to end) |
| I1-H6 | fixed `table.plan` (`_names_no_result_column` ends the scope; the stacked second header line stays part of its header) | ZR-11; TM-03 kept green |
| I1-M1 | fixed `tokenizer._apply_row_facts` + NR-MULTI reason in `rules.py` | ZR-06 (fuzzy, unresolved, and the exact-header control) |
| I1-M2 | fixed `table.py` + `tokenizer._apply_row_facts` (specimen cell -> section evidence) | ZR-07 |
| I1-M3 | fixed `table._emit_row` (value cell only) | ZR-08 |
| I1-M4 | fixed `table._qualifier_only` (`name` continuation for identity qualifiers) | ZR-09 |
| I1-M5 | fixed `tests/test_review_tokenizer_trace.py` (oracle on the full text, hand-listed unread lines and footers) | TK-01 golden |
| I1-M6 | fixed (independent completeness check) | ZR-10 |
| I1-M7 | fixed (DECISIONS T08 records the dev evidence and the restored covers) | dev dumps |
| I1-L1 | fixed (PROGRESS wording; the number re-verified) | — |
| I1-L2 | fixed (independent fictional strings in tests and comments) | AD-01, AD-03 |
| I1-L3 | fixed (`assign_cells` cap assigns the rest and records a doubt) | — |
| I1-L4 | open (T14: the panel x-span is in `RowFacts`) | — |

Every ZR test fails on the unfixed tree `bc86cbe` (26 of 35; one only because the old classifier has no `in_table`
parameter) and passes on the fixed tree; the 9 controls pass on both.

**Metric movement** (details in DECISIONS T08): dev native M1 266 -> 216 / 6192 (released wrong 52 -> 2), scan
250 -> 243, photo 454 -> 449, rot90 77 -> 76; correct pairs, M2, M2_post, M4, M5, M6 unchanged on every dev rendering;
M7 rises by the rows and lines that are now reviewed instead of silent. Test split (CI profile, aggregate only): M1 native
82 -> 65, scan 82 -> 76, photo 193 -> 189, csv 0 and rot90 46 unchanged; M2 and M2_post unchanged everywhere; ratchet
PASS and ratcheted forward; judge digest unchanged.

**Gate:** ruff clean; full suite 2564 passed, 17 xfailed; `REQUIRE_E2E_UI=1 pytest tests/e2e_ui` 13 passed; `make eval`
ratchet PASS; ratcheted forward.

**Open after T08:** I1-L4; the glued OCR header cell "Result Unit" is not detected as a header (T16/T19); the generic
`name` continuation of plan 4.2 rule 5 needs a method vocabulary that covers the IN-C methods (T09/T14).
