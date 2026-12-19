"""Table model tests for the header-aware reader (plans/P3.md section 9.2, TM-01..20).

The lines are built by hand: each cell is ``(x, text)``, 5 pt per character, 10 pt text, 16 pt row pitch. The
expectations come from how a lab table reads (which column a cell belongs to, which value is the current result),
never from the code's own output."""
from __future__ import annotations

from app.services.lab_engine import table as tm
from app.services.lab_engine.tokenizer import parse_lab_text_traced

W = 5.0   # points per character
H = 10.0


def mk_line(i, y, cells, page=1):
    out = []
    for x, text in cells:
        words, pos = [], x
        for w in text.split(" "):
            words.append((w, pos, pos + W * len(w)))
            pos += W * (len(w) + 1)
        out.append(tm.Cell(text, x, x + W * len(text), 1.0, words))
    return tm.Line(i, page, out, y, y + H, H)


def build(rows, y0=100.0, pitch=16.0, page=1, start=0):
    return [mk_line(start + k, y0 + k * pitch, cells, page) for k, cells in enumerate(rows)]


def run(rows, **kw):
    lines = build(rows, **kw)
    texts = ["   ".join(c.text for c in ln.cells) for ln in lines]
    return tm.plan(texts, lines), texts


def kinds(items):
    return [it.kind for it in items]


def rows_of(items):
    return [it for it in items if it.kind == "row"]


HDR = [(40, "Test Name"), (200, "Result"), (260, "Units"), (330, "Reference Range")]


def test_tm_01_header_roles_of_a_plain_four_column_header():
    hdr = tm.detect_header(build([HDR])[0].cells)
    assert [c.role for c in hdr.columns] == [tm.NAME, tm.RESULT, tm.UNIT, tm.RANGE]
    assert hdr.fuzzy is False


def test_tm_02_ocr_damaged_and_glued_header_words_are_read_fuzzily():
    h1 = tm.detect_header(build([[(40, "Test"), (150, "Prev1ous"), (240, "Curent"), (330, "Unit"), (390, "Range")]])[0].cells)
    assert [c.role for c in h1.columns] == [tm.NAME, tm.PREV, tm.CUR, tm.UNIT, tm.RANGE] and h1.fuzzy
    h2 = tm.detect_header(build([[(40, "Test"), (150, "PreviousResult"), (260, "CurrentResult"), (370, "Ref.Range")]])[0].cells)
    assert [c.role for c in h2.columns] == [tm.NAME, tm.PREV, tm.CUR, tm.RANGE]


def test_tm_03_a_header_split_over_two_stacked_lines_is_one_header():
    rows = [[(40, "Test"), (200, "Result"), (260, "Unit"), (330, "Bio. Ref.")], [(40, "Name"), (330, "Interval")]]
    # the first line alone is already a header (4 roles); the stray "Interval" line must not become a row
    items, _ = run(rows + [[(40, "Sodium"), (200, "139"), (260, "mmol/L"), (330, "135-145")]])
    assert kinds(items)[0] == "header" and len(rows_of(items)) == 1


def test_tm_04_a_data_row_and_a_two_cell_line_are_not_headers():
    assert tm.detect_header(build([[(40, "Sodium"), (200, "139"), (260, "mmol/L"), (330, "135-145")]])[0].cells) is None
    assert tm.detect_header(build([[(40, "Test"), (200, "Result")]])[0].cells) is None


def test_tm_05_two_name_columns_make_two_panels_split_between_them():
    hdr = tm.detect_header(build([[(40, "Test"), (120, "Result"), (180, "Unit"), (300, "Test"), (380, "Result"),
                                   (440, "Unit")]])[0].cells)
    assert len(hdr.panels) == 2 and [c.role for c in hdr.panels[1]] == [tm.NAME, tm.RESULT, tm.UNIT]
    assert hdr.panels[0][-1].x1 < hdr.panel_split[0] < hdr.panels[1][0].x0
    items, _ = run([[(40, "Test"), (120, "Result"), (180, "Unit"), (300, "Test"), (380, "Result"), (440, "Unit")],
                    [(40, "Hb"), (120, "14.2"), (180, "g/dL"), (300, "Na"), (380, "139"), (440, "mmol/L")]])
    got = sorted(it.text for it in rows_of(items))
    assert got == ["Hb   14.2   g/dL", "Na   139   mmol/L"]


def test_tm_06_a_right_aligned_result_still_belongs_to_the_result_column():
    # header "Result" spans 200-230; a right-aligned value ends at 230 and starts at 215
    items, _ = run([HDR, [(40, "Potassium"), (215, "4.2"), (260, "mmol/L"), (330, "3.5-5.1")]])
    assert rows_of(items)[0].text == "Potassium   4.2   mmol/L   3.5-5.1"


def test_tm_07_a_cell_across_two_columns_without_a_gap_is_column_doubt():
    # "mmol/L3.5-5.1" printed as one cell (x 300..365) straddling the Units (260) and Reference (330) columns
    items, _ = run([HDR, [(40, "Potassium"), (200, "4.2"), (300, "mmol/L3.5-5.1")]])
    assert rows_of(items)[0].facts.column_doubt is True


def test_tm_08_a_method_line_under_the_name_is_dropped_and_recorded():
    items, _ = run([HDR, [(40, "Hemoglobin (Hb)"), (200, "13.6"), (260, "g/dL"), (330, "13.0-17.0")], [(40, "Photometry")]])
    (row,) = rows_of(items)
    assert "Photometry" not in row.text and row.ids == (1, 2) and row.facts.continuations == ["method"]
    assert "line" not in kinds(items)[1:]


def test_tm_09_a_second_labelled_sex_option_joins_the_range_of_the_row_above():
    items, _ = run([HDR, [(40, "Hemoglobin"), (200, "13.6"), (260, "g/dL"), (330, "M: 13.0 - 17.0")],
                    [(330, "F: 12.0 - 15.0")]])
    (row,) = rows_of(items)
    assert row.text.endswith("M: 13.0 - 17.0 F: 12.0 - 15.0") and row.facts.continuations == ["range_option"]


def test_tm_10_the_current_column_wins_over_the_previous_one():
    hdr = [(40, "Test"), (150, "Previous"), (230, "Current"), (310, "Unit"), (370, "Range")]
    items, _ = run([hdr, [(40, "Haemoglobin"), (150, "11.8"), (230, "13.9"), (310, "g/dL"), (370, "13.0-17.0")]])
    (row,) = rows_of(items)
    assert row.text == "Haemoglobin   13.9   g/dL   13.0-17.0" and row.facts.value_choice == "header"


def test_tm_11_the_newest_date_wins_wherever_the_column_sits():
    left = [(40, "Test"), (150, "26/03/2026"), (230, "19/02/2026"), (310, "12/01/2026"), (390, "Unit")]
    right = [(40, "Test"), (150, "12/01/2026"), (230, "19/02/2026"), (310, "26/03/2026"), (390, "Unit")]
    (a,) = rows_of(run([left, [(40, "Potassium"), (150, "6.9"), (230, "5.1"), (310, "4.2"), (390, "mmol/L")]])[0])
    (b,) = rows_of(run([right, [(40, "Potassium"), (150, "4.2"), (230, "5.1"), (310, "6.9"), (390, "mmol/L")]])[0])
    assert a.text == b.text == "Potassium   6.9   mmol/L"


def test_tm_12_an_ambiguous_date_order_gives_every_candidate_not_a_pick():
    # 05/06/2026 vs 06/05/2026: day-first says the right column is newer, month-first says the left one is
    hdr = [(40, "Test"), (150, "05/06/2026"), (250, "06/05/2026"), (350, "Unit")]
    (row,) = rows_of(run([hdr, [(40, "Potassium"), (150, "4.2"), (250, "6.9"), (350, "mmol/L")]])[0])
    assert row.facts.value_choice == "unresolved" and "4.2" in row.text and "6.9" in row.text


def test_tm_13_a_qualified_value_in_the_newest_column_is_the_value_never_the_range():
    hdr = [(40, "Test"), (150, "Previous"), (230, "Current"), (310, "Unit"), (370, "Reference")]
    items, texts = run([hdr, [(40, "CRP"), (150, "6.7"), (230, "> 5.8"), (310, "mg/L"), (370, "< 5.0")]])
    (row,) = rows_of(items)
    assert row.text == "CRP   > 5.8   mg/L   < 5.0"
    parsed = parse_lab_text_traced(row.text).rows[0].row
    assert (parsed.qualifier, parsed.value, parsed.ref_high) == (">", 5.8, 5.0)


def test_tm_14_an_empty_newest_column_never_borrows_an_older_value():
    hdr = [(40, "Test"), (150, "Previous"), (230, "Current"), (310, "Unit")]
    items, _ = run([hdr, [(40, "Potassium"), (150, "4.2"), (310, "mmol/L")]])
    assert kinds(items) == ["header", "unread"] and not rows_of(items)


def test_tm_15_column_roles_are_forgotten_at_a_new_header_and_a_page_break():
    from app.services.review.layout import DocumentLayout, PageLayout, VisualCell, VisualLine, LayoutToken

    def vline(page, y, cells):
        vcells, toks = [], []
        for x, text in cells:
            tk = [LayoutToken(text, (x, y, x + W * len(text), y + H))]
            vcells.append(VisualCell(text, tk[0].bbox, 1.0, tk))
            toks += tk
        return VisualLine(text="   ".join(t for _, t in cells), bbox=(cells[0][0], y, cells[-1][0] + 40, y + H),
                          tokens=toks, id=0, page=page, cells=vcells)

    p1 = [vline(1, 100, [(40, "Test"), (150, "Previous"), (230, "Current"), (310, "Unit")]),
          vline(1, 116, [(40, "Potassium"), (150, "4.2"), (230, "6.9"), (310, "mmol/L")])]
    # page 2 has NO header and unaligned data: two bare numbers must stay ambiguous (never the page 1 roles)
    p2 = [vline(2, 100, [(40, "Sodium"), (95, "139"), (140, "141"), (200, "mmol/L")])]
    texts = [ln.text for ln in p1 + p2]
    pages = [PageLayout(1, 595, 842, "pt", "text", lines=p1), PageLayout(2, 595, 842, "pt", "text", lines=p2)]
    doc = DocumentLayout.build("pdf", "\n".join(texts), ["\n".join(ln.text for ln in p1), p2[0].text], pages)
    tp = parse_lab_text_traced("\n".join(texts), layout=doc)
    k = next(r.row for r in tp.rows if r.row.name == "Potassium")
    na = next(r.row for r in tp.rows if r.row.name == "Sodium")
    assert k.value == 6.9
    assert na.value is None and na.candidates == [139.0, 141.0]


def test_tm_16_a_following_page_without_a_header_continues_the_table_when_its_rows_align():
    p1 = build([HDR, [(40, "Sodium"), (200, "139"), (260, "mmol/L"), (330, "135-145")]], page=1)
    p2 = build([[(40, "Potassium"), (200, "4.2"), (260, "mmol/L"), (330, "3.5-5.1")]], page=2, start=2, y0=100)
    lines = p1 + p2
    texts = ["   ".join(c.text for c in ln.cells) for ln in lines]
    items = tm.plan(texts, lines)
    assert [it.kind for it in items if it.kind == "row"] == ["row", "row"]
    assert rows_of(items)[1].facts.header == "exact"


def test_tm_17_a_unit_in_the_result_column_title_applies_to_rows_without_a_unit_cell():
    hdr = [(40, "Test"), (200, "Result (x10^3/uL)"), (330, "Reference")]
    (row,) = rows_of(run([hdr, [(40, "WBC"), (200, "7.2"), (330, "4.0-11.0")]])[0])
    assert row.text == "WBC   7.2   x10^3/uL   4.0-11.0" and row.facts.unit_source == "header"


def test_tm_18_method_and_technology_cells_never_reach_the_row():
    hdr = [(40, "Test Name"), (160, "Technology"), (260, "Value"), (320, "Units"), (380, "Bio. Ref. Interval")]
    (row,) = rows_of(run([hdr, [(40, "Potassium"), (160, "ISE Indirect"), (260, "6.9"), (320, "mmol/L"),
                                (380, "3.5-5.1")]])[0])
    assert row.text == "Potassium   6.9   mmol/L   3.5-5.1"


def test_tm_19_a_name_line_without_a_value_cell_is_never_a_row_and_its_digits_stay_name():
    items, _ = run([HDR, [(40, "GLUCOSE (PP, 2 Hrs)")], [(40, "Method: GOD-POD")],
                    [(40, "FBS"), (200, "186"), (260, "mg/dL"), (330, "70 - 100")]])
    assert [it.text for it in rows_of(items)] == ["FBS   186   mg/dL   70 - 100"]
    assert any(it.kind == "line" and "GLUCOSE" in it.text for it in items)


def test_tm_20_a_section_heading_ends_the_scope_and_aligned_rows_resume_the_table():
    items, _ = run([HDR, [(40, "Sodium"), (200, "139"), (260, "mmol/L"), (330, "135-145")], [(40, "LIPID PROFILE")],
                    [(40, "Cholesterol"), (200, "180"), (260, "mg/dL"), (330, "< 200")]])
    assert [it.kind for it in items] == ["header", "row", "line", "row"]
    assert rows_of(items)[1].text == "Cholesterol   180   mg/dL   < 200"


def test_tm_21_negative_lower_bounds_are_read_as_ranges():
    # base excess is normal between -2 and +2 mmol/L, printed three ways
    for line in ("Base Excess   -1.5   mmol/L   (-2.0-2.0)", "Base Excess   -1.5   mmol/L   -2 to +2",
                 "Base Excess   -1.5   mmol/L   (-2.0 - +2.0)"):
        (row,) = [t.row for t in parse_lab_text_traced(line).rows]
        assert (row.value, row.unit, row.ref_low, row.ref_high) == (-1.5, "mmol/L", -2.0, 2.0), line


def test_tm_22_a_line_that_names_an_analyte_is_never_a_section_heading():
    from app.services.lab_engine.tokenizer import _is_section_heading

    assert _is_section_heading("HEMATOLOGY") and _is_section_heading("URINE ROUTINE EXAMINATION")
    assert not _is_section_heading("ESR") and not _is_section_heading("HEMOGLOBIN")


def test_tm_23_several_bare_numbers_in_one_cell_that_fit_no_column_are_all_candidates():
    # three numbers printed together under the first date column: which one is the newest is not printed
    hdr = [(40, "Test"), (150, "05/01/2026"), (250, "06/02/2026"), (350, "07/03/2026"), (450, "Unit")]
    (row,) = rows_of(run([hdr, [(40, "Potassium"), (170, "4.2 5.1 6.9"), (450, "mmol/L")]])[0])
    assert row.facts.value_choice == "unresolved" and row.text.startswith("Potassium   4.2 5.1 6.9")


def test_tm_24_numbers_that_line_up_with_their_own_date_columns_are_split_and_the_newest_is_read():
    hdr = [(40, "Test"), (150, "05/01/2026"), (250, "06/02/2026"), (350, "07/03/2026"), (450, "Unit")]
    (row,) = rows_of(run([hdr, [(40, "Potassium"), (150, "4.2"), (250, "5.1"), (350, "6.9"), (450, "mmol/L")]])[0])
    assert row.text == "Potassium   6.9   mmol/L" and row.facts.value_choice == "header"


def test_tm_25_an_assay_note_beside_the_second_sex_option_is_a_method_whatever_its_words():
    """"Uricase   F: 2.6 - 6.0" under "Uric Acid   4.0   mg/dL   M: 3.5 - 7.2": the name-column cell is the assay note of
    the row above (a closed list of method words cannot name every enzyme); the F option belongs to the row, so a woman's
    interval is on the page and the registry range is never needed (S4)."""
    hdr = [(40, "Investigation"), (300, "Result"), (372, "Units"), (448, "Reference Value")]
    rows = [hdr, [(40, "Uric Acid"), (300, "4.0"), (372, "mg/dL"), (448, "M: 3.5 - 7.2")],
            [(40, "Uricase"), (448, "F: 2.6 - 6.0")]]
    (row,) = rows_of(run(rows)[0])
    assert row.text == "Uric Acid   4.0   mg/dL   M: 3.5 - 7.2 F: 2.6 - 6.0" and row.facts.continuations == ["method", "range_option"]
    # a name that IS an analyte is never swallowed as a note, and without a labelled option above there is no note
    items, _ = run([hdr, [(40, "Uric Acid"), (300, "4.0"), (372, "mg/dL"), (448, "3.5 - 7.2")], [(40, "Uricase"), (448, "F: 2.6 - 6.0")]])
    assert len(rows_of(items)) == 1 and rows_of(items)[0].text == "Uric Acid   4.0   mg/dL   3.5 - 7.2"
