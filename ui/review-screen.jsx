{

// review-screen.jsx — Review screen (PRD FR-1.6, FR-7.1; plans/P2.md section 8.2).
//
//   window.ReviewScreen({ jobId, onConfirmed, onCancel })
//
// Shows what was READ from the report (extracted values, where each came from, how confidently it was read, and
// why a row needs review) and lets the clinician accept, edit, delete and restore rows, convert or dismiss unread
// lines, add a missed result, and confirm. Every change is saved at once (PATCH/POST); Confirm sends the revision
// the clinician saw.
//
// S1: nothing on this screen is a computed result. The API sends no computed flag, score or alert before confirm
// (plan 4.2); the only flag shown is the one PRINTED on the report, labelled as printed. Do not add one.

const { useState, useEffect, useRef } = React;
const REVIEW_API = `${window.location.origin}/api/v1/jobs`;

const SPECIMEN_OPTIONS = [
  { value: 'serum', label: 'Blood (serum or plasma)' },
  { value: 'urine', label: 'Urine' },
  { value: 'csf', label: 'CSF' },
  { value: 'fluid', label: 'Body fluid' },
  { value: 'other', label: 'Other' },
];
const SPECIMEN_LABEL = { serum: 'Blood', urine: 'Urine', csf: 'CSF', fluid: 'Body fluid', other: 'Other', unknown: 'Not set' };
const FLAG_OPTIONS = [
  { value: '', label: 'None printed' },
  { value: 'H', label: 'H (high)' },
  { value: 'L', label: 'L (low)' },
  { value: 'HH', label: 'HH (critically high)' },
  { value: 'LL', label: 'LL (critically low)' },
  { value: 'ABN', label: 'ABN (abnormal)' },
];
const EDIT_FIELD_LABEL = {
  name_raw: 'Test name', value_raw: 'Result', unit_raw: 'Unit', ref_low: 'Range low', ref_high: 'Range high',
  ref_text: 'Range', printed_flag: 'Printed flag', specimen: 'Specimen', status: 'Status', kind: 'Type',
};

// API refusal codes (plans/P2.md 4.4/4.5, rows.py) -> the form field the message belongs under.
const FIELD_FOR_CODE = {
  NAME_REQUIRED: 'name_raw', VALUE_REQUIRED: 'value_raw', INVALID_VALUE: 'value_raw', UNIT_REQUIRED: 'unit_raw',
  INVALID_UNIT: 'unit_raw', INVALID_RANGE: 'ref', SPECIMEN_REQUIRED: 'specimen', INVALID_SPECIMEN: 'specimen',
  INVALID_FLAG: 'printed_flag',
};

// The server's acceptance rules (rows.acceptance_errors, S6/S5), mirrored so Accept can say what is missing
// before it asks. The server still decides; its messages win when they differ.
const ACCEPT_HELP = {
  VALUE_REQUIRED: 'Enter a result before this row can be used.',
  UNIT_REQUIRED: 'Enter the unit first: this result cannot be read safely without one.',
  SPECIMEN_REQUIRED: 'Choose the specimen first (blood, urine, CSF, fluid or other).',
};
function acceptanceProblem(row) {
  const codes = row.review_codes || [];
  if (row.value_num == null && !String(row.text_value || '').trim()) return 'VALUE_REQUIRED';
  if (codes.includes('NR-UNIT') && !String(row.unit_raw || '').trim()) return 'UNIT_REQUIRED';
  if (codes.includes('NR-SPECIMEN') && row.specimen === 'unknown') return 'SPECIMEN_REQUIRED';
  return null;
}

// A row action (Accept, Delete, Restore, Undo accept) that the server refused with a field error, i.e. a 422 whose
// code maps to a form field. The mirror above cannot know every server rule (a unit is required for ANY number of an
// analyte that has a unit, also when the extractor did not flag the unit), so the server's own message must still be
// shown: open the form on that field with it, as Accept does for the mirrored rules (P2 review F5). A deleted row
// cannot be edited, so its message goes next to the row. Every other refusal already shows its message.
function refusedActionView(row, out) {
  if (!out || out.ok || !out.fieldErrors || !Object.keys(out.fieldErrors).length) return null;
  if (row.status === 'deleted') return { message: Object.values(out.fieldErrors).join(' ') };
  return { editor: row.kind === 'unread_line' ? 'convert' : 'edit', errors: out.fieldErrors };
}

const KEYS_HELP = 'Keyboard: ↑ and ↓ move between rows, Enter accepts the row (or converts an unread line), E edits it, Esc closes the form.';
const ADD_BUTTON_ID = 'review-add-row-button';

// ── small helpers ─────────────────────────────────────────────────────────────────────────────────────────────

async function reviewRequest(url, { method = 'GET', json } = {}) {
  const options = { method };
  if (json !== undefined) {
    options.headers = { 'Content-Type': 'application/json' };
    options.body = JSON.stringify(json);
  }
  let res;
  try {
    res = await apiFetch(url, options);
  } catch (e) {
    return { ok: false, status: 0, body: null, code: 'NETWORK', message: 'The server could not be reached. Check the connection and try again.', error: null };
  }
  const body = await res.json().catch(() => null);
  const error = body && body.error && typeof body.error === 'object' ? body.error : null;
  return { ok: res.ok, status: res.status, body, code: error ? error.code : null, error,
           message: apiErrorMessage(body, `The request failed (${res.status}).`) };
}

function num(n) {
  return n == null || Number.isNaN(Number(n)) ? '' : String(Number(n));
}

function boundsText(lo, hi) {
  if (lo != null && hi != null) return `${num(lo)} – ${num(hi)}`;
  if (lo != null) return `from ${num(lo)}`;
  if (hi != null) return `up to ${num(hi)}`;
  return '';
}

// The printed range, plus the numeric range the engine will use when the text says something else.
function rangeDisplay(row) {
  const text = String(row.ref_text || '').trim();
  const bounds = boundsText(row.ref_low, row.ref_high);
  if (!text) return { text: bounds || '—', used: '' };
  if (!bounds) return { text, used: '' };
  const nums = (text.match(/-?\d+(?:\.\d+)?/g) || []).map(Number);
  const want = [row.ref_low, row.ref_high].filter(v => v != null).map(Number);
  const same = nums.length === want.length && nums.every((v, i) => v === want[i]);
  return { text, used: same ? '' : bounds };
}

function rowLocation(row, fileKind) {
  if (row.origin === 'manual') return 'Added by clinician';
  if (row.source_page != null) return `p. ${row.source_page}`;
  if (fileKind === 'csv' || row.origin === 'csv') return 'CSV';
  return 'Not located on the page';
}

function statusInfo(row) {
  if (row.status === 'deleted') return { icon: '✕', word: row.kind === 'unread_line' ? 'Dismissed' : 'Deleted', color: TONE.muted };
  if (row.status === 'accepted') return { icon: '✓', word: 'Accepted', color: TONE.ok };
  if (row.status === 'edited') return { icon: '✎', word: 'Edited', color: TONE.ok };
  if (row.status === 'added') return { icon: '+', word: 'Added', color: TONE.ok };
  if (row.needs_review) return { icon: '◬', word: 'Needs review', color: TONE.warn };
  return { icon: '○', word: 'Pending', color: TONE.muted, hint: 'Not flagged: accepted as shown when you confirm.' };
}

function reviewGroup(row) {
  if (row.needs_review && row.status === 'pending') return 0;   // still needs the clinician
  if (row.needs_review) return 1;                                 // flagged, already resolved
  return 2;
}

// Needs-review pending first, then needs-review resolved, then the rest; document order inside each group.
function sortedRowIds(rows) {
  return rows.slice()
    .sort((a, b) => reviewGroup(a) - reviewGroup(b) || a.row_index - b.row_index)
    .map(r => r.row_id);
}

function rowLabel(row) {
  if (row.kind === 'unread_line') return 'unread line';
  return row.name_raw || 'unnamed row';
}

function fmtEditValue(v) {
  if (v == null || v === '') return '—';
  return String(v);
}

function formatWhen(at) {
  try { return new Date(at).toLocaleString(); } catch (e) { return String(at || ''); }
}

// ── page image ────────────────────────────────────────────────────────────────────────────────────────────────

// The page PNG needs the bearer header, so it is fetched (apiFetch) into an object URL, revoked on change/unmount.
function usePageImage(jobId, n, scale, enabled) {
  const [state, setState] = useState({ url: null, error: '', loading: false });
  useEffect(() => {
    if (!enabled || !n) {
      setState({ url: null, error: '', loading: false });
      return undefined;
    }
    let cancelled = false;
    let objectUrl = null;
    setState({ url: null, error: '', loading: true });
    apiFetch(`${REVIEW_API}/${encodeURIComponent(jobId)}/pages/${n}.png?scale=${scale}`)
      .then(async (res) => {
        if (!res.ok) {
          const body = await res.json().catch(() => ({}));
          throw new Error(apiErrorMessage(body, 'The page image is not available.'));
        }
        return res.blob();
      })
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setState({ url: objectUrl, error: '', loading: false });
      })
      .catch((err) => {
        if (!cancelled) setState({ url: null, error: err.message || 'The page image is not available.', loading: false });
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [jobId, n, scale, enabled]);
  return state;
}

const paneButton = {
  padding: '5px 10px', borderRadius: '6px', border: '1px solid var(--border)', background: 'var(--bg-elevated)',
  color: 'var(--text-secondary)', fontSize: '12px', fontWeight: 600, cursor: 'pointer', minWidth: '32px',
};

// Boxes are placed in percent of the page (bbox / page size), so they follow the image at any render scale or
// zoom: PDF boxes are in displayed-page points, image boxes in pixels of the EXIF-transposed image (plan 6.2).
function PagePane({ jobId, data, pageN, setPageN, selectedRow, onSelectRow, open }) {
  const [zoom, setZoom] = useState(1);
  const scrollRef = useRef(null);
  const isCsv = data.file_kind === 'csv' || !data.page_count;
  const page = (data.pages || []).find(p => p.n === pageN) || null;
  const scale = data.file_kind === 'image' ? 1 : 2;
  const img = usePageImage(jobId, pageN, scale, open && !isCsv);

  const boxes = (!page || isCsv) ? [] : data.rows.filter(r =>
    r.source_page === pageN && Array.isArray(r.source_bbox) && r.source_bbox.length === 4 && r.status !== 'deleted');

  // Bring the selected row's box into view inside the page pane only (the row list never jumps).
  useEffect(() => {
    if (!open || !img.url || !selectedRow || !scrollRef.current) return;
    const el = scrollRef.current.querySelector(`[data-bbox-row="${selectedRow.row_id}"]`);
    if (!el) return;
    const c = scrollRef.current;
    const cr = c.getBoundingClientRect();
    const br = el.getBoundingClientRect();
    c.scrollTop += (br.top - cr.top) - (c.clientHeight / 2 - br.height / 2);
    c.scrollLeft += (br.left - cr.left) - (c.clientWidth / 2 - br.width / 2);
  }, [open, img.url, selectedRow && selectedRow.row_id, pageN, zoom]);

  if (isCsv) {
    return (
      <div style={{ fontSize: '13px', color: 'var(--text-secondary)', lineHeight: 1.6 }}>
        <p style={{ margin: '0 0 10px' }}>This report was uploaded as a CSV file, so there is no page image. The selected row's line in the file:</p>
        <pre data-testid="source-line" style={{ margin: 0, padding: '10px 12px', background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: '6px', fontFamily: 'var(--font-mono)', fontSize: '12px', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
          {selectedRow ? (selectedRow.source_text || 'This row has no source line (added by a clinician).') : 'Select a row to see its line.'}
        </pre>
      </div>
    );
  }

  const count = data.page_count || 0;
  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', flexWrap: 'wrap', marginBottom: '8px' }}>
        <div role="group" aria-label="Page" style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
          <button type="button" className="rv-pane-btn" style={paneButton} aria-label="Previous page" disabled={pageN <= 1} onClick={() => setPageN(pageN - 1)}>‹</button>
          <span aria-live="polite" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--text-secondary)', whiteSpace: 'nowrap' }}>Page {pageN} of {count}</span>
          <button type="button" className="rv-pane-btn" style={paneButton} aria-label="Next page" disabled={pageN >= count} onClick={() => setPageN(pageN + 1)}>›</button>
        </div>
        <div role="group" aria-label="Zoom" style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
          <button type="button" className="rv-pane-btn" style={paneButton} aria-label="Zoom out" disabled={zoom <= 1} onClick={() => setZoom(z => Math.max(1, z - 0.5))}>−</button>
          <span style={{ fontSize: '12px', color: 'var(--text-muted)', fontFamily: 'var(--font-mono)', minWidth: '44px', textAlign: 'center' }}>{Math.round(zoom * 100)} %</span>
          <button type="button" className="rv-pane-btn" style={paneButton} aria-label="Zoom in" disabled={zoom >= 2.5} onClick={() => setZoom(z => Math.min(2.5, z + 0.5))}>+</button>
        </div>
      </div>
      <div ref={scrollRef} className="rv-page-scroll" style={{ border: '1px solid var(--border)', borderRadius: '8px', background: '#fff' }}>
        {img.loading && <div style={{ padding: '40px 16px', textAlign: 'center', fontSize: '12px', color: 'var(--text-muted)' }}>Loading page {pageN}…</div>}
        {img.error && !img.loading && <div role="status" style={{ padding: '24px 16px', fontSize: '13px', color: 'var(--text-secondary)' }}>{img.error}</div>}
        {img.url && (
          <div style={{ position: 'relative', width: `${zoom * 100}%`, lineHeight: 0 }}>
            <img data-testid="page-image" src={img.url} alt={`Page ${pageN} of ${count} of the uploaded report`}
              style={{ width: '100%', height: 'auto', display: 'block' }} />
            {page && boxes.map((r) => {
              const [x0, y0, x1, y1] = r.source_bbox;
              const W = page.width || 1;
              const H = page.height || 1;
              const selected = selectedRow && selectedRow.row_id === r.row_id;
              const pending = r.needs_review && r.status === 'pending';
              const border = selected ? `3px solid ${TONE.info}`
                : pending ? `2px dashed ${TONE.warnBorder}` : '1px solid oklch(0.55 0.01 260 / 0.35)';
              // The label goes beside the box when there is room (it would cover the line above otherwise).
              const labelPos = x1 / W < 0.68 ? { left: 'calc(100% + 6px)', top: '-2px' }
                : y0 / H < 0.04 ? { left: '-1px', top: 'calc(100% + 2px)' } : { left: '-1px', bottom: 'calc(100% + 2px)' };
              return (
                <button key={r.row_id} type="button" tabIndex={-1}
                  data-testid={`bbox-${r.row_index}`} data-bbox-row={r.row_id}
                  aria-label={`Show ${rowLabel(r)} in the list`}
                  onClick={() => onSelectRow(r.row_id)}
                  style={{
                    position: 'absolute', padding: 0, cursor: 'pointer', borderRadius: '3px', border,
                    left: `calc(${(x0 / W) * 100}% - 3px)`, top: `calc(${(y0 / H) * 100}% - 2px)`,
                    width: `calc(${((x1 - x0) / W) * 100}% + 6px)`, height: `calc(${((y1 - y0) / H) * 100}% + 4px)`,
                    background: selected ? 'oklch(0.48 0.15 255 / 0.12)' : pending ? 'oklch(0.75 0.14 60 / 0.10)' : 'transparent',
                    zIndex: selected ? 3 : pending ? 2 : 1,
                  }}>
                  {selected && (
                    <span style={{
                      position: 'absolute', ...labelPos,
                      background: TONE.info, color: '#fff', fontSize: '11px', fontWeight: 700, lineHeight: 1.3,
                      padding: '2px 6px', borderRadius: '3px', whiteSpace: 'nowrap', fontFamily: 'var(--font-sans)',
                    }}>{r.kind === 'unread_line' ? 'Unread line' : (r.name_raw || 'Row')}</span>
                  )}
                </button>
              );
            })}
          </div>
        )}
      </div>
      <div style={{ display: 'flex', gap: '14px', flexWrap: 'wrap', marginTop: '8px', fontSize: '11px', color: 'var(--text-muted)' }}>
        <span><span aria-hidden="true" style={{ display: 'inline-block', width: '14px', height: '9px', border: `2px dashed ${TONE.warnBorder}`, marginRight: '5px', verticalAlign: 'middle' }} />Needs review</span>
        <span><span aria-hidden="true" style={{ display: 'inline-block', width: '14px', height: '9px', border: `3px solid ${TONE.info}`, marginRight: '5px', verticalAlign: 'middle' }} />Selected row</span>
        {selectedRow && selectedRow.source_page == null && selectedRow.status !== 'deleted' && (
          <span style={{ color: TONE.warn, fontWeight: 600 }}>The selected row has no position on the page.</span>
        )}
      </div>
    </div>
  );
}

// ── the edit form (edit a row, convert an unread line, add a missed result) ───────────────────────────────────

const inputStyle = (invalid) => ({
  width: '100%', background: 'var(--bg-surface)', border: `1px solid ${invalid ? TONE.danger : 'var(--border-strong)'}`,
  borderRadius: '6px', padding: '8px 10px', color: 'var(--text-primary)', fontSize: '13px', boxSizing: 'border-box',
});
const labelStyle = { display: 'block', fontSize: '11px', fontWeight: 700, color: 'var(--text-secondary)', textTransform: 'uppercase', letterSpacing: '0.05em', marginBottom: '4px' };

function FieldError({ id, message }) {
  if (!message) return null;
  return <div id={id} role="alert" style={{ marginTop: '4px', fontSize: '12px', color: TONE.danger, fontWeight: 600 }}>{message}</div>;
}

function initialValues(mode, row) {
  if (mode !== 'edit' || !row) {
    return { name_raw: '', value_raw: '', unit_raw: '', ref_low: '', ref_high: '', specimen: '', printed_flag: '' };
  }
  return {
    name_raw: row.name_raw || '',
    value_raw: row.value_raw != null ? String(row.value_raw) : (row.text_value || ''),
    unit_raw: row.unit_raw || '',
    ref_low: num(row.ref_low),
    ref_high: num(row.ref_high),
    specimen: row.specimen || 'unknown',
    printed_flag: row.printed_flag || '',
  };
}

function parseBound(text) {
  const t = String(text || '').trim();
  if (!t) return { ok: true, value: null };
  if (!/^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(t)) return { ok: false };
  return { ok: true, value: Number(t) };
}

// Focus a form field and centre it: at phone width the sticky Confirm bar would otherwise cover it.
function focusField(el) {
  if (!el) return;
  el.focus({ preventScroll: true });
  el.scrollIntoView({ block: 'center' });
}

function RowEditor({ mode, row, uid, initialErrors, formError, busy, patient, onSave, onCancel }) {
  const [values, setValues] = useState(() => initialValues(mode, row));
  const [errors, setErrors] = useState(initialErrors || {});
  const refs = { name_raw: useRef(null), value_raw: useRef(null), unit_raw: useRef(null), ref: useRef(null), specimen: useRef(null), printed_flag: useRef(null) };
  const isConvert = mode === 'convert';
  const isAdd = mode === 'add';
  const needsAll = isConvert || isAdd;

  useEffect(() => { setErrors(initialErrors || {}); }, [initialErrors]);

  // Focus the field that needs attention, else the result (edit) or the name (convert/add).
  useEffect(() => {
    const first = Object.keys(initialErrors || {})[0];
    const target = (first && refs[first]) || (needsAll ? refs.name_raw : refs.value_raw);
    if (target) focusField(target.current);
  }, [initialErrors]);

  const set = (k) => (e) => {
    const v = e.target.value;
    setValues(prev => ({ ...prev, [k]: v }));
  };

  const submit = async (e) => {
    e.preventDefault();
    if (busy) return;
    const errs = {};
    const name = values.name_raw.trim();
    const value = values.value_raw.trim();
    if (!name) errs.name_raw = 'Enter the test name.';
    if (!value) errs.value_raw = 'Enter a result.';
    if (needsAll && !values.specimen) errs.specimen = 'Choose the specimen (blood, urine, CSF, fluid or other).';
    const lo = parseBound(values.ref_low);
    const hi = parseBound(values.ref_high);
    if (!lo.ok || !hi.ok) errs.ref = 'Enter the range as numbers with a decimal point, for example 3.5 and 5.1.';
    else if (lo.value != null && hi.value != null && lo.value > hi.value) errs.ref = 'The low end of the range must not be above the high end.';
    if (Object.keys(errs).length) {
      setErrors(errs);
      const first = ['name_raw', 'value_raw', 'unit_raw', 'ref', 'specimen'].find(k => errs[k]);
      if (first) focusField(refs[first].current);
      return;
    }

    let payload;
    if (needsAll) {
      payload = { name_raw: name, value_raw: value, specimen: values.specimen };
      if (values.unit_raw.trim()) payload.unit_raw = values.unit_raw.trim();
      if (lo.value != null) payload.ref_low = lo.value;
      if (hi.value != null) payload.ref_high = hi.value;
      if (isConvert && values.printed_flag) payload.printed_flag = values.printed_flag;
    } else {
      const orig = initialValues('edit', row);
      payload = {};
      if (name !== orig.name_raw.trim()) payload.name_raw = name;
      if (value !== orig.value_raw.trim()) payload.value_raw = value;
      if (values.unit_raw.trim() !== orig.unit_raw.trim()) payload.unit_raw = values.unit_raw.trim() || null;
      const origLo = parseBound(orig.ref_low).value;
      const origHi = parseBound(orig.ref_high).value;
      if (lo.value !== origLo || hi.value !== origHi) {
        payload.ref_low = lo.value;
        payload.ref_high = hi.value;
      }
      if (values.specimen !== orig.specimen) payload.specimen = values.specimen;
      if (values.printed_flag !== orig.printed_flag) payload.printed_flag = values.printed_flag || null;
    }
    const result = await onSave(payload);
    if (result && result.fieldErrors) {
      setErrors(result.fieldErrors);
      const first = Object.keys(result.fieldErrors)[0];
      if (first && refs[first]) focusField(refs[first].current);
    }
  };

  const sexMissing = !patient || !patient.sex;
  const rangeHelp = row && /sex|age/i.test(row.review_reason || '') && (sexMissing || !patient || patient.age == null)
    ? 'Sex or age was not given at upload. Enter the range that applies to this patient.'
    : 'Leave both empty to use no printed range.';
  const title = isAdd ? 'Add a missed result' : isConvert ? 'Add this line as a result' : `Edit ${rowLabel(row)}`;
  const id = (k) => `${uid}-${k}`;
  const describedBy = (k, extra) => [errors[k] ? id(`${k}-err`) : null, extra].filter(Boolean).join(' ') || undefined;
  const specimenChoices = (!needsAll && values.specimen === 'unknown')
    ? [{ value: 'unknown', label: 'Not set (choose one)' }, ...SPECIMEN_OPTIONS]
    : SPECIMEN_OPTIONS;

  return (
    <form onSubmit={submit} aria-label={title} noValidate
      style={{ padding: '14px', background: 'var(--bg-elevated)', border: `1px solid ${TONE.info}`, borderRadius: '8px' }}>
      <div style={{ fontSize: '13px', fontWeight: 800, color: 'var(--text-primary)', marginBottom: '10px' }}>{title}</div>
      {isConvert && row && row.source_text && (
        <div style={{ marginBottom: '12px', fontSize: '12px', color: 'var(--text-secondary)' }}>
          Line on the report: <code style={{ fontFamily: 'var(--font-mono)', background: 'var(--bg-surface)', padding: '2px 6px', borderRadius: '4px', border: '1px solid var(--border)', overflowWrap: 'anywhere' }}>{row.source_text}</code>
        </div>
      )}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: '12px' }}>
        <div>
          <label htmlFor={id('name')} style={labelStyle}>Test name</label>
          <input id={id('name')} ref={refs.name_raw} data-testid="row-edit-name" value={values.name_raw} onChange={set('name_raw')}
            maxLength={120} autoComplete="off" aria-invalid={!!errors.name_raw} aria-describedby={describedBy('name_raw')} style={inputStyle(errors.name_raw)} />
          <FieldError id={id('name_raw-err')} message={errors.name_raw} />
        </div>
        <div>
          <label htmlFor={id('value')} style={labelStyle}>Result</label>
          <input id={id('value')} ref={refs.value_raw} data-testid="row-edit-value" value={values.value_raw} onChange={set('value_raw')}
            autoComplete="off" inputMode="text" aria-invalid={!!errors.value_raw} aria-describedby={describedBy('value_raw', id('value-help'))}
            style={{ ...inputStyle(errors.value_raw), fontFamily: 'var(--font-mono)' }} />
          <div id={id('value-help')} style={{ marginTop: '4px', fontSize: '11px', color: 'var(--text-muted)' }}>A number with a decimal point (6.9, &lt;0.01), a range (2-4), a titre (1:160) or a word (Reactive).</div>
          <FieldError id={id('value_raw-err')} message={errors.value_raw} />
        </div>
        <div>
          <label htmlFor={id('unit')} style={labelStyle}>Unit</label>
          <input id={id('unit')} ref={refs.unit_raw} data-testid="row-edit-unit" value={values.unit_raw} onChange={set('unit_raw')}
            maxLength={32} autoComplete="off" aria-invalid={!!errors.unit_raw} aria-describedby={describedBy('unit_raw')}
            style={{ ...inputStyle(errors.unit_raw), fontFamily: 'var(--font-mono)' }} />
          <FieldError id={id('unit_raw-err')} message={errors.unit_raw} />
        </div>
        <fieldset style={{ border: 'none', padding: 0, margin: 0, minWidth: 0 }} aria-describedby={describedBy('ref', id('ref-help'))}>
          <legend style={labelStyle}>Reference range</legend>
          <div style={{ display: 'flex', gap: '6px', alignItems: 'center' }}>
            <label htmlFor={id('lo')} className="sr-only">Range low</label>
            <input id={id('lo')} ref={refs.ref} data-testid="row-edit-ref-low" value={values.ref_low} onChange={set('ref_low')} placeholder="low"
              inputMode="decimal" autoComplete="off" aria-invalid={!!errors.ref} style={{ ...inputStyle(errors.ref), fontFamily: 'var(--font-mono)' }} />
            <span aria-hidden="true" style={{ color: 'var(--text-muted)' }}>–</span>
            <label htmlFor={id('hi')} className="sr-only">Range high</label>
            <input id={id('hi')} data-testid="row-edit-ref-high" value={values.ref_high} onChange={set('ref_high')} placeholder="high"
              inputMode="decimal" autoComplete="off" aria-invalid={!!errors.ref} style={{ ...inputStyle(errors.ref), fontFamily: 'var(--font-mono)' }} />
          </div>
          <div id={id('ref-help')} style={{ marginTop: '4px', fontSize: '11px', color: 'var(--text-muted)' }}>
            {row && row.ref_text ? <>Printed: <span style={{ fontFamily: 'var(--font-mono)' }}>{row.ref_text}</span>. </> : null}{rangeHelp}
          </div>
          <FieldError id={id('ref-err')} message={errors.ref} />
        </fieldset>
        <div>
          <label htmlFor={id('specimen')} style={labelStyle}>Specimen</label>
          <select id={id('specimen')} ref={refs.specimen} data-testid="row-edit-specimen" value={values.specimen} onChange={set('specimen')}
            aria-invalid={!!errors.specimen} aria-describedby={describedBy('specimen', id('specimen-help'))} style={inputStyle(errors.specimen)}>
            {needsAll && <option value="">Choose…</option>}
            {specimenChoices.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
          <div id={id('specimen-help')} style={{ marginTop: '4px', fontSize: '11px', color: 'var(--text-muted)' }}>Blood reference ranges and critical limits are not applied to urine, CSF, fluid or other specimens.</div>
          <FieldError id={id('specimen-err')} message={errors.specimen} />
        </div>
        {!isAdd && (
          <div>
            <label htmlFor={id('flag')} style={labelStyle}>Flag printed on the report</label>
            <select id={id('flag')} ref={refs.printed_flag} data-testid="row-edit-flag" value={values.printed_flag} onChange={set('printed_flag')}
              aria-invalid={!!errors.printed_flag} aria-describedby={describedBy('printed_flag')} style={inputStyle(errors.printed_flag)}>
              {FLAG_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            <FieldError id={id('printed_flag-err')} message={errors.printed_flag} />
          </div>
        )}
      </div>
      {formError && <div role="alert" style={{ marginTop: '12px', fontSize: '12px', color: TONE.danger, fontWeight: 600 }}>{formError}</div>}
      <div style={{ display: 'flex', gap: '8px', marginTop: '14px', flexWrap: 'wrap' }}>
        <Button type="submit" data-testid="row-save" disabled={busy} style={{ padding: '8px 16px', fontSize: '12px' }}>
          {busy ? 'Saving…' : isAdd || isConvert ? 'Add result' : 'Save'}
        </Button>
        <Button type="button" variant="ghost" onClick={onCancel} disabled={busy} style={{ padding: '8px 16px', fontSize: '12px' }}>Cancel</Button>
        <span style={{ alignSelf: 'center', fontSize: '11px', color: 'var(--text-muted)' }}>Esc cancels.</span>
      </div>
    </form>
  );
}

// ── one row ───────────────────────────────────────────────────────────────────────────────────────────────────

const actionStyle = { padding: '6px 11px', fontSize: '12px', borderRadius: '6px' };

function RowActions({ row, busy, locked, onAction }) {
  if (locked) return null;
  const name = rowLabel(row);
  const b = (key, label, variant, extra = {}) => (
    <Button key={key} type="button" variant={variant} disabled={busy} onClick={() => onAction(key, row)}
      aria-label={`${label} ${name}`} data-testid={`row-${key}-${row.row_index}`} style={{ ...actionStyle, ...(extra.style || {}) }}>
      {label}
    </Button>
  );
  const danger = { style: { color: TONE.danger } };
  let buttons;
  if (row.status === 'deleted') buttons = [b('restore', 'Restore', 'ghost')];
  else if (row.kind === 'unread_line') buttons = [b('convert', 'Convert', 'primary'), b('dismiss', 'Dismiss', 'ghost', danger)];
  else if (row.status === 'pending') buttons = [b('accept', 'Accept', 'primary'), b('edit', 'Edit', 'ghost'), b('delete', 'Delete', 'ghost', danger)];
  else if (row.status === 'accepted') buttons = [b('edit', 'Edit', 'ghost'), b('unaccept', 'Undo accept', 'ghost'), b('delete', 'Delete', 'ghost', danger)];
  else buttons = [b('edit', 'Edit', 'ghost'), b('delete', 'Delete', 'ghost', danger)];
  return <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>{buttons}</div>;
}

function ReviewChips({ row }) {
  if (!row.needs_review || !row.review_reason) return null;
  const resolved = row.status !== 'pending';
  const reasons = String(row.review_reason).split('; ').filter(Boolean);
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
      {reasons.map((text, i) => (
        <span key={i} style={{
          display: 'inline-flex', alignItems: 'flex-start', gap: '4px', fontSize: '12px', lineHeight: 1.35,
          padding: '3px 8px', borderRadius: '12px', fontWeight: 600,
          color: resolved ? 'var(--text-secondary)' : TONE.warn,
          background: resolved ? 'var(--bg-elevated)' : 'oklch(0.75 0.14 60 / 0.14)',
          border: `1px solid ${resolved ? 'var(--border)' : 'oklch(0.75 0.14 60 / 0.55)'}`,
        }}>
          <span aria-hidden="true">{resolved ? '✓' : '◬'}</span>
          <span>{resolved ? <span className="sr-only">Reviewed: </span> : null}{text}</span>
        </span>
      ))}
    </div>
  );
}

function EditHistory({ edits }) {
  if (!edits || !edits.length) return null;
  return (
    <details style={{ marginTop: '6px', fontSize: '11px', color: 'var(--text-muted)' }}>
      <summary style={{ cursor: 'pointer', fontWeight: 600 }}>History ({edits.length})</summary>
      <ul style={{ margin: '6px 0 0', paddingLeft: '16px', lineHeight: 1.6 }}>
        {edits.map((e, i) => (
          <li key={i}>
            {EDIT_FIELD_LABEL[e.field] || e.field}: <span style={{ fontFamily: 'var(--font-mono)' }}>{fmtEditValue(e.old_value)} → {fmtEditValue(e.new_value)}</span>
            {' '}· {e.username || 'a clinician'} · {formatWhen(e.at)}
          </li>
        ))}
      </ul>
    </details>
  );
}

function ReviewRow({ row, fileKind, selected, tabbable, busy, locked, rowRef, onSelect, onAction }) {
  const st = statusInfo(row);
  const pending = row.needs_review && row.status === 'pending';
  const deleted = row.status === 'deleted';
  const unread = row.kind === 'unread_line';
  const range = rangeDisplay(row);
  const unitMissing = (row.review_codes || []).includes('NR-UNIT') && !row.unit_raw;
  return (
    <div role="row" ref={rowRef} tabIndex={tabbable ? 0 : -1} aria-selected={selected}
      data-testid={`review-row-${row.row_index}`} data-row-id={row.row_id}
      className={`rv-row${unread ? ' rv-unread' : ''}`}
      onFocus={() => onSelect(row.row_id, { fromFocus: true })}
      onClick={(e) => {
        if (e.target.closest('button, a, input, select, textarea, summary')) return;
        onSelect(row.row_id);
        e.currentTarget.focus({ preventScroll: true });
      }}
      style={{
        padding: '12px 12px 12px 10px', cursor: 'default',
        borderBottom: '1px solid var(--border)',
        borderLeft: `4px solid ${pending ? TONE.warnBorder : 'transparent'}`,
        background: pending ? 'oklch(0.75 0.14 60 / 0.07)' : 'var(--bg-surface)',
        boxShadow: selected ? `inset 0 0 0 2px ${TONE.info}` : 'none',
        opacity: deleted ? 0.62 : 1,
        scrollMarginTop: '70px', scrollMarginBottom: '140px',
      }}>
      <div role="gridcell" className="rv-c-name">
        {unread ? (
          <>
            <div style={{ fontSize: '12px', fontWeight: 800, color: 'var(--text-primary)' }}>Unread line</div>
            <div style={{ marginTop: '2px', fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--text-secondary)', textDecoration: deleted ? 'line-through' : 'none' }}>
              “{row.source_text || '(no text)'}”
            </div>
          </>
        ) : (
          <div style={{ fontSize: '13px', fontWeight: 700, color: 'var(--text-primary)', textDecoration: deleted ? 'line-through' : 'none' }}>{row.name_raw || '(no name)'}</div>
        )}
        <div style={{ marginTop: '2px', fontSize: '11px', color: 'var(--text-muted)' }}>
          {!unread && (row.analyte_display ? `Recognised as ${row.analyte_display}` : 'Not recognised')}
          {!unread && ' · '}
          {SPECIMEN_LABEL[row.specimen] || row.specimen} · {rowLocation(row, fileKind)}
        </div>
        <EditHistory edits={row.edits} />
      </div>
      <div role="gridcell" className="rv-c-value">
        <span className="rv-label">Result</span>
        <span style={{ fontFamily: 'var(--font-mono)', fontSize: '13px', fontWeight: 700, color: 'var(--text-primary)' }}>
          {row.value_raw != null && row.value_raw !== '' ? row.value_raw : (row.text_value || '—')}
        </span>
      </div>
      <div role="gridcell" className="rv-c-unit">
        <span className="rv-label">Unit</span>
        {unitMissing
          ? <span style={{ fontSize: '12px', fontWeight: 700, color: TONE.warn }}>missing</span>
          : <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--text-secondary)' }}>{row.unit_raw || '—'}</span>}
      </div>
      <div role="gridcell" className="rv-c-range">
        <span className="rv-label">Range</span>
        <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--text-secondary)' }}>{range.text}</span>
        {range.used && <div style={{ fontSize: '11px', color: 'var(--text-muted)' }}>Used: {range.used}</div>}
      </div>
      <div role="gridcell" className="rv-c-flag" title="The flag printed on the report (not computed)">
        <span className="rv-label">Printed flag</span>
        <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700, color: 'var(--text-secondary)' }}>{row.printed_flag || '—'}</span>
      </div>
      <div role="gridcell" className="rv-c-conf">
        <span className="rv-label">Read confidence</span>
        <ConfidenceDot value={row.confidence} />
      </div>
      <div role="gridcell" className="rv-c-reason"><ReviewChips row={row} /></div>
      <div role="gridcell" className="rv-c-status">
        <span title={st.hint} style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', fontSize: '12px', fontWeight: 700, color: st.color, whiteSpace: 'nowrap' }}>
          <span aria-hidden="true">{st.icon}</span>{st.word}
        </span>
      </div>
      <div role="gridcell" className="rv-c-actions">
        <RowActions row={row} busy={busy} locked={locked} onAction={onAction} />
      </div>
    </div>
  );
}

// ── the screen ────────────────────────────────────────────────────────────────────────────────────────────────

function ReviewScreen({ jobId, onConfirmed, onCancel }) {
  const [data, setData] = useState(null);
  const [loadError, setLoadError] = useState('');
  const [order, setOrder] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [pageN, setPageN] = useState(1);
  const [showPage, setShowPage] = useState(null);         // null until the first layout measurement
  const [wide, setWide] = useState(() => window.innerWidth >= 1180);
  const [busyRow, setBusyRow] = useState(null);
  const [rowMessages, setRowMessages] = useState({});     // row_id -> {text, tone}
  const [editor, setEditor] = useState(null);             // {mode, rowId, errors, formError}
  const [banner, setBanner] = useState(null);             // {text, tone}
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [confirmError, setConfirmError] = useState('');
  const [liveText, setLiveText] = useState('');
  const rowRefs = useRef({});
  const screenRef = useRef(null);
  const headingRef = useRef(null);
  const focusedOnce = useRef(false);
  const retryRef = useRef(null);
  const base = `${REVIEW_API}/${encodeURIComponent(jobId)}`;

  const load = async ({ keepOrder = true } = {}) => {
    clearTimeout(retryRef.current);
    const r = await reviewRequest(`${base}/extraction`);
    if (!r.ok) {
      setLoadError(r.status === 404 ? 'This report was not found, or it is not yours.' : r.message);
      return null;
    }
    const next = r.body;
    setLoadError('');
    setData(next);
    setOrder(prev => {
      if (!keepOrder || !prev.length) return sortedRowIds(next.rows);
      const known = new Set(next.rows.map(x => x.row_id));
      const kept = prev.filter(id => known.has(id));
      const keptSet = new Set(kept);
      return kept.concat(sortedRowIds(next.rows.filter(x => !keptSet.has(x.row_id))));
    });
    if (['queued', 'extracting'].includes(next.status)) {
      retryRef.current = setTimeout(() => load(), 3000);
    }
    return next;
  };

  useEffect(() => {
    load({ keepOrder: false });
    return () => clearTimeout(retryRef.current);
  }, [jobId]);

  // Two panes when the screen is wide enough; otherwise the page sits above the list and starts collapsed.
  useEffect(() => {
    const el = screenRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(entries => {
      const w = entries[0].contentRect.width;
      const isWide = w >= 880;
      setWide(isWide);
      setShowPage(prev => (prev === null ? isWide : prev));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [data != null]);

  // Move focus to the heading once the screen has loaded (the view changed under the user).
  useEffect(() => {
    if (data && !focusedOnce.current && headingRef.current) {
      focusedOnce.current = true;
      headingRef.current.focus({ preventScroll: true });
    }
  }, [data]);

  const rows = data ? data.rows : [];
  const byId = {};
  rows.forEach(r => { byId[r.row_id] = r; });
  const ordered = order.map(id => byId[id]).filter(Boolean);
  const selectedRow = selectedId ? byId[selectedId] : null;
  const locked = !data || data.status !== 'awaiting_review' || data.review_state === 'confirmed';

  // Selecting a row shows its page.
  useEffect(() => {
    if (selectedRow && selectedRow.source_page) setPageN(selectedRow.source_page);
  }, [selectedId]);

  const select = (id, { focus = false, fromFocus = false } = {}) => {
    setSelectedId(id);
    if (focus && !fromFocus) {
      const el = rowRefs.current[id];
      if (el) {
        el.focus({ preventScroll: true });
        el.scrollIntoView({ block: 'nearest' });
      }
    }
  };

  const setRowMessage = (rowId, text, tone = 'danger') => {
    setRowMessages(prev => {
      const next = { ...prev };
      if (text) next[rowId] = { text, tone }; else delete next[rowId];
      return next;
    });
  };

  const applyWrite = (body) => {
    setData(prev => {
      if (!prev) return prev;
      const exists = prev.rows.some(r => r.row_id === body.row.row_id);
      const nextRows = exists ? prev.rows.map(r => (r.row_id === body.row.row_id ? body.row : r)) : prev.rows.concat([body.row]);
      return { ...prev, rows: nextRows, revision: body.revision, review_state: body.review_state, counts: body.counts };
    });
    setOrder(prev => (prev.includes(body.row.row_id) ? prev : prev.concat([body.row.row_id])));
    const warnings = (body.warnings || []).join(' ');
    setRowMessage(body.row.row_id, warnings, 'warn');
    setConfirmError('');
  };

  // A refused write: reload when the server's state moved on, else explain next to the row (or in the form).
  const handleWriteError = async (r, rowId) => {
    if (r.status === 409 && r.code === 'ROW_VERSION_CONFLICT') {
      await load();
      const text = 'This row was changed elsewhere since you loaded it. The latest version is shown now: check it again.';
      setRowMessage(rowId, text);
      return { formError: `${text} Then save again.` };
    }
    if (r.status === 409 || r.status === 404) {
      await load();
      setBanner({ text: r.message, tone: 'danger' });
      return { formError: r.message };
    }
    if (r.status === 422) {
      const field = FIELD_FOR_CODE[r.code];
      if (field) return { fieldErrors: { [field]: r.message } };
      setRowMessage(rowId, r.message);
      return { formError: r.message };
    }
    setRowMessage(rowId, r.message);
    return { formError: r.message };
  };

  const patchRow = async (row, json) => {
    setBusyRow(row.row_id);
    const r = await reviewRequest(`${base}/extraction/rows/${encodeURIComponent(row.row_id)}`, { method: 'PATCH', json: { version: row.version, ...json } });
    setBusyRow(null);
    if (r.ok) {
      applyWrite(r.body);
      return { ok: true, body: r.body };
    }
    return handleWriteError(r, row.row_id);
  };

  const openEditor = (mode, row, errors) => {
    setEditor({ mode, rowId: row ? row.row_id : null, errors: errors || null, formError: '' });
    if (row) setSelectedId(row.row_id);
  };

  const closeEditor = () => {
    const ed = editor;
    setEditor(null);
    setTimeout(() => {
      if (ed && ed.mode === 'add') { const b = document.getElementById(ADD_BUTTON_ID); if (b) b.focus(); return; }
      const el = ed && rowRefs.current[ed.rowId];
      if (el) el.focus({ preventScroll: true });
    }, 0);
  };

  const announce = (text) => { setLiveText(''); setTimeout(() => setLiveText(text), 30); };

  // Show a refused row action's field error (refusedActionView); true when the form was opened (it takes focus).
  const showRefusal = (row, out) => {
    const view = refusedActionView(row, out);
    if (!view) return false;
    if (view.editor) {
      openEditor(view.editor, row, view.errors);
      return true;
    }
    setRowMessage(row.row_id, view.message);
    return false;
  };

  const onAction = async (action, row) => {
    if (locked || busyRow) return;
    setRowMessage(row.row_id, '');
    setSelectedId(row.row_id);
    let formOpened = false;
    if (action === 'accept') {
      const problem = acceptanceProblem(row);
      if (problem) {
        openEditor('edit', row, { [FIELD_FOR_CODE[problem]]: ACCEPT_HELP[problem] });
        return;
      }
      const out = await patchRow(row, { status: 'accepted' });
      if (out.ok) announce(`${rowLabel(row)} accepted.`);
      else formOpened = showRefusal(row, out);
    } else if (action === 'edit') {
      openEditor('edit', row);
    } else if (action === 'convert') {
      openEditor('convert', row);
    } else if (action === 'delete' || action === 'dismiss') {
      if (editor && editor.rowId === row.row_id) setEditor(null);
      const out = await patchRow(row, { status: 'deleted' });
      if (out.ok) announce(`${rowLabel(row)} ${action === 'dismiss' ? 'dismissed' : 'deleted'}. Restore is available.`);
      else formOpened = showRefusal(row, out);
    } else if (action === 'restore' || action === 'unaccept') {
      const out = await patchRow(row, { status: 'pending' });
      if (out.ok) announce(`${rowLabel(row)} ${action === 'restore' ? 'restored' : 'is no longer accepted'}.`);
      else formOpened = showRefusal(row, out);
    }
    // After a status change keep keyboard focus on that row (its buttons were replaced). Edit/Convert and a refused
    // action's form take focus themselves.
    if (!['edit', 'convert'].includes(action) && !formOpened) {
      setTimeout(() => {
        const el = rowRefs.current[row.row_id];
        if (el && !el.contains(document.activeElement)) el.focus({ preventScroll: true });
      }, 0);
    }
  };

  const saveEditor = async (payload) => {
    if (!editor) return null;
    if (editor.mode === 'add') {
      setBusyRow('new');
      const r = await reviewRequest(`${base}/extraction/rows`, { method: 'POST', json: payload });
      setBusyRow(null);
      if (r.ok) {
        applyWrite(r.body);
        setEditor(null);
        setSelectedId(r.body.row.row_id);
        announce(`${r.body.row.name_raw} added.`);
        setTimeout(() => select(r.body.row.row_id, { focus: true }), 0);
        return { ok: true };
      }
      const out = await handleWriteError(r, 'new');
      if (out.formError) setEditor(ed => (ed ? { ...ed, formError: out.formError } : ed));
      return out;
    }
    const row = byId[editor.rowId];
    if (!row) { setEditor(null); return null; }
    if (!Object.keys(payload).length) {
      closeEditor();
      setRowMessage(row.row_id, 'No changes to save.', 'info');
      return { ok: true };
    }
    const out = await patchRow(row, payload);
    if (out.ok) {
      closeEditor();
      announce(`${rowLabel(out.body.row)} saved.`);
      return out;
    }
    if (out.formError) setEditor(ed => (ed ? { ...ed, formError: out.formError } : ed));
    return out;
  };

  // Keys (plans/P2.md 8.2): handled on the list when focus is not in a form field.
  const onGridKeyDown = (e) => {
    if (e.key === 'Escape') {
      if (editor) { e.preventDefault(); closeEditor(); }
      return;
    }
    const t = e.target;
    const tag = (t.tagName || '').toLowerCase();
    if (['input', 'select', 'textarea'].includes(tag) || t.isContentEditable || (t.closest && t.closest('form'))) return;
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const ids = ordered.map(r => r.row_id);
    if (!ids.length) return;
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
      e.preventDefault();
      const at = ids.indexOf(selectedId);
      let next;
      if (e.key === 'Home') next = 0;
      else if (e.key === 'End') next = ids.length - 1;
      else if (at < 0) next = 0;
      else next = Math.min(ids.length - 1, Math.max(0, at + (e.key === 'ArrowDown' ? 1 : -1)));
      select(ids[next], { focus: true });
      return;
    }
    if (t.getAttribute && t.getAttribute('role') !== 'row') return;     // Enter on a button presses that button
    const row = byId[t.getAttribute('data-row-id')] || selectedRow;
    if (!row || locked) return;
    if (e.key === 'Enter') {
      e.preventDefault();
      if (row.status === 'deleted') { setRowMessage(row.row_id, 'This row is deleted. Use Restore to bring it back.', 'info'); return; }
      if (row.kind === 'unread_line') { onAction('convert', row); return; }
      if (row.status === 'pending') { onAction('accept', row); return; }
      setRowMessage(row.row_id, 'This row is already reviewed. Press E to edit it.', 'info');
    } else if (e.key === 'e' || e.key === 'E') {
      e.preventDefault();
      if (row.status === 'deleted') { setRowMessage(row.row_id, 'Restore this row before editing it.', 'info'); return; }
      onAction(row.kind === 'unread_line' ? 'convert' : 'edit', row);
    }
  };

  const confirm = async () => {
    if (!data || confirmBusy) return;
    setConfirmBusy(true);
    setConfirmError('');
    const r = await reviewRequest(`${base}/extraction/confirm`, { method: 'POST', json: { revision: data.revision } });
    if (r.ok) {
      setConfirmBusy(false);
      if (onConfirmed) onConfirmed(r.body);
      return;
    }
    if (r.status === 409 && ['REVIEW_CHANGED', 'REVIEW_INCOMPLETE', 'JOB_NOT_AWAITING_REVIEW', 'NOTHING_TO_CONFIRM'].includes(r.code)) {
      await load();
      let text = r.message;
      if (r.code === 'REVIEW_CHANGED') text = `${r.message} The latest version is now shown.`;
      if (r.code === 'REVIEW_INCOMPLETE' && r.error && r.error.pending_review != null) {
        text = `${r.message} ${r.error.pending_review} row${r.error.pending_review === 1 ? '' : 's'} left.`;
        const first = (r.error.row_ids || [])[0];
        if (first) setTimeout(() => select(first, { focus: true }), 0);
      }
      setConfirmError(text);
    } else {
      setConfirmError(r.message);
    }
    setConfirmBusy(false);
  };

  // ── render ──────────────────────────────────────────────────────────────────────────────────────────────────

  if (!data) {
    return (
      <div data-testid="review-screen" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        {loadError ? (
          <>
            <ApiErrorAlert message={loadError} />
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              <Button type="button" onClick={() => load({ keepOrder: false })}>Try again</Button>
              {onCancel && <Button type="button" variant="ghost" onClick={onCancel}>Back</Button>}
            </div>
          </>
        ) : (
          <div role="status" style={{ fontSize: '13px', color: 'var(--text-muted)' }}>Loading the extracted results…</div>
        )}
      </div>
    );
  }

  const counts = data.counts || {};
  const pendingReview = counts.pending_review || 0;
  const total = rows.filter(r => r.status !== 'deleted').length;
  const confirmable = rows.filter(r => r.kind === 'row' && ['accepted', 'edited', 'added', 'pending'].includes(r.status)).length;
  const ready = !locked && data.review_state === 'ready_to_confirm';
  const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  const highlighted = (n) => (n === 1 ? 'highlighted row' : `${n} highlighted rows`);
  let helper;
  if (locked) helper = 'This review is closed.';
  else if (pendingReview > 0) helper = `Review the ${highlighted(pendingReview)} to enable Confirm`;
  else if (confirmable === 0) helper = 'Add or restore at least one result to enable Confirm';
  else if (!ready) helper = 'Some rows cannot be used as they stand; edit them to enable Confirm';
  else helper = `Ready to confirm ${plural(confirmable, 'result')}`;

  const patient = data.patient || {};
  const sexText = patient.sex ? patient.sex.charAt(0).toUpperCase() + patient.sex.slice(1) : 'Sex not given';
  const ageText = patient.age != null ? `${patient.age} years` : 'age not given';
  const reviewAllText = data.review_all
    ? ((data.warnings || []).find(w => /No results could be read/i.test(w)) || 'No results could be read automatically. Check the whole report against the page and add each result.')
    : null;
  const otherWarnings = (data.warnings || []).filter(w => w !== reviewAllText);
  const tabbableId = selectedId && byId[selectedId] ? selectedId : (ordered[0] && ordered[0].row_id);
  const twoPane = wide && showPage;
  const showPageNow = showPage === null ? wide : showPage;

  const confirmedNotice = data.review_state === 'confirmed' || ['scoring', 'completed'].includes(data.status);

  return (
    <div ref={screenRef} className="rv-screen" data-testid="review-screen" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
      <div className="sr-only" aria-live="polite" role="status">{liveText}</div>

      {reviewAllText && <UncertaintyBanner strong message={reviewAllText} role="alert" data-testid="review-all-banner" />}

      <div style={{ display: 'flex', justifyContent: 'space-between', gap: '12px', flexWrap: 'wrap', alignItems: 'flex-start' }}>
        <div style={{ minWidth: 0 }}>
          <h2 ref={headingRef} tabIndex={-1} style={{ fontSize: '18px', fontWeight: 800, color: 'var(--text-primary)', margin: 0 }}>Review the extracted results</h2>
          <p style={{ fontSize: '13px', color: 'var(--text-secondary)', margin: '4px 0 0', maxWidth: '70ch', lineHeight: 1.5 }}>
            Check each result against the page. Highlighted rows must be accepted, edited or deleted before you can confirm;
            rows that are not flagged are accepted as shown. Nothing is scored until you confirm.
          </p>
          <p style={{ fontSize: '12px', color: 'var(--text-muted)', margin: '6px 0 0' }}>
            Patient (as entered at upload): <strong style={{ color: 'var(--text-secondary)' }}>{sexText}, {ageText}</strong>
            {(!patient.sex || patient.age == null) && ' — sex- or age-specific ranges cannot be applied; enter the range on a row where needed.'}
          </p>
        </div>
        <div data-testid="review-counter" role="status" aria-live="polite" style={{
          display: 'inline-flex', alignItems: 'center', gap: '8px', padding: '8px 12px', borderRadius: '8px', whiteSpace: 'nowrap',
          fontSize: '14px', fontWeight: 800,
          color: pendingReview > 0 ? TONE.warn : TONE.ok,
          background: pendingReview > 0 ? 'oklch(0.75 0.14 60 / 0.14)' : 'oklch(0.46 0.19 145 / 0.10)',
          border: `1px solid ${pendingReview > 0 ? 'oklch(0.75 0.14 60 / 0.55)' : 'oklch(0.46 0.19 145 / 0.35)'}`,
        }}>
          <span aria-hidden="true">{pendingReview > 0 ? '◬' : '✓'}</span>
          {pendingReview} of {total} need review
        </div>
      </div>

      {otherWarnings.map((w, i) => <UncertaintyBanner key={i} message={w} />)}
      {(data.notes || []).length > 0 && (
        <ul style={{ margin: 0, paddingLeft: '18px', fontSize: '12px', color: 'var(--text-muted)', lineHeight: 1.6 }}>
          {data.notes.map((n, i) => <li key={i}>{n}</li>)}
        </ul>
      )}
      {banner && (
        <div style={{ display: 'flex', gap: '8px', alignItems: 'flex-start' }}>
          <div style={{ flex: 1 }}><ApiErrorAlert message={banner.text} /></div>
          <Button type="button" variant="ghost" onClick={() => setBanner(null)} style={actionStyle} aria-label="Dismiss this message">✕</Button>
        </div>
      )}
      {confirmedNotice && (
        <div role="status" style={{ padding: '12px 14px', borderRadius: '8px', border: '1px solid oklch(0.46 0.19 145 / 0.35)', background: 'oklch(0.46 0.19 145 / 0.08)', fontSize: '13px', color: 'var(--text-primary)', display: 'flex', gap: '12px', alignItems: 'center', flexWrap: 'wrap' }}>
          <span>✓ This review was confirmed{data.confirmed_at ? ` on ${formatWhen(data.confirmed_at)}` : ''}. It can no longer be changed here.</span>
          {onConfirmed && <Button type="button" onClick={() => onConfirmed({ job_id: data.job_id, status: data.status })} style={actionStyle}>Show the result</Button>}
        </div>
      )}
      {locked && !confirmedNotice && (
        <div role="status" style={{ display: 'flex', gap: '12px', alignItems: 'center', flexWrap: 'wrap', fontSize: '13px', color: 'var(--text-secondary)' }}>
          <span>{data.status === 'failed' ? 'Reading this report failed. Upload it again.' : 'The report is still being read…'}</span>
          {data.status !== 'failed' && <Button type="button" variant="ghost" onClick={() => load()} style={actionStyle}>Check again</Button>}
        </div>
      )}

      <div className={`rv-layout${twoPane ? ' rv-two-pane' : ''}`}>
        <section aria-label="Source page" className="rv-page-pane" style={{ background: 'var(--bg-surface)', border: '1px solid var(--border)', borderRadius: '10px', padding: '12px', minWidth: 0 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', marginBottom: showPageNow ? '10px' : 0 }}>
            <span style={{ fontSize: '11px', fontWeight: 700, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.08em' }}>Source</span>
            <button type="button" aria-expanded={!!showPageNow} aria-controls="review-page-body" onClick={() => setShowPage(!showPageNow)} className="rv-pane-btn" style={paneButton}>
              {showPageNow ? 'Hide page' : 'Show page'}
            </button>
          </div>
          <div id="review-page-body" hidden={!showPageNow}>
            {showPageNow && (
              <PagePane jobId={jobId} data={data} pageN={pageN} setPageN={setPageN} selectedRow={selectedRow}
                onSelectRow={(id) => select(id, { focus: true })} open={!!showPageNow} />
            )}
          </div>
        </section>

        <section aria-label="Extracted results" style={{ minWidth: 0 }}>
          <div className="rv-table" style={{ background: 'var(--bg-surface)', border: '1px solid var(--border)', borderRadius: '10px', overflow: 'hidden' }}>
            <p id="review-keys-help" style={{ margin: 0, padding: '8px 12px', fontSize: '11px', color: 'var(--text-muted)', borderBottom: '1px solid var(--border)', background: 'var(--bg-elevated)' }}>{KEYS_HELP}</p>
            <div role="grid" aria-label="Extracted results" aria-describedby="review-keys-help" onKeyDown={onGridKeyDown}>
              <div role="row" className="rv-head" style={{ padding: '8px 12px 8px 14px', borderBottom: '1px solid var(--border)', fontSize: '10px', fontWeight: 800, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>
                <span role="columnheader" className="rv-c-name">Test</span>
                <span role="columnheader" className="rv-c-value">Result</span>
                <span role="columnheader" className="rv-c-unit">Unit</span>
                <span role="columnheader" className="rv-c-range">Range</span>
                <span role="columnheader" className="rv-c-flag" title="Flag printed on the report">Printed</span>
                <span role="columnheader" className="rv-c-conf">Read</span>
                <span role="columnheader" className="rv-c-reason">Why review</span>
                <span role="columnheader" className="rv-c-status">Status</span>
                <span role="columnheader" className="rv-c-actions">Actions</span>
              </div>
              {ordered.length === 0 && (
                <div role="row"><div role="gridcell" style={{ padding: '20px 14px', fontSize: '13px', color: 'var(--text-muted)' }}>No rows were read from this report. Add each result with “Add a missed result”.</div></div>
              )}
              {ordered.map(row => {
                const msg = rowMessages[row.row_id];
                const editing = editor && editor.rowId === row.row_id && editor.mode !== 'add';
                return (
                  <React.Fragment key={row.row_id}>
                    <ReviewRow row={row} fileKind={data.file_kind} selected={row.row_id === selectedId}
                      tabbable={row.row_id === tabbableId} busy={busyRow === row.row_id} locked={locked}
                      rowRef={el => { if (el) rowRefs.current[row.row_id] = el; else delete rowRefs.current[row.row_id]; }}
                      onSelect={select} onAction={onAction} />
                    {(msg || editing) && (
                      <div role="row">
                        <div role="gridcell" style={{ padding: '10px 12px 12px 14px', borderBottom: '1px solid var(--border)', background: 'var(--bg-surface)' }}>
                          {msg && (
                            <div role={msg.tone === 'danger' ? 'alert' : 'status'} style={{ fontSize: '12px', fontWeight: 600, marginBottom: editing ? '10px' : 0, color: msg.tone === 'danger' ? TONE.danger : msg.tone === 'warn' ? TONE.warn : 'var(--text-secondary)' }}>
                              <span aria-hidden="true">{msg.tone === 'danger' ? '✕ ' : msg.tone === 'warn' ? '◬ ' : 'ℹ '}</span>{msg.text}
                            </div>
                          )}
                          {editing && (
                            <RowEditor key={`${editor.mode}-${row.row_id}`} mode={editor.mode} row={row} uid={`edit-${row.row_index}`}
                              initialErrors={editor.errors} formError={editor.formError} busy={busyRow === row.row_id}
                              patient={patient} onSave={saveEditor} onCancel={closeEditor} />
                          )}
                        </div>
                      </div>
                    )}
                  </React.Fragment>
                );
              })}
            </div>
          </div>

          {!locked && (
            <div style={{ marginTop: '12px' }} onKeyDown={(e) => { if (e.key === 'Escape' && editor && editor.mode === 'add') { e.preventDefault(); closeEditor(); } }}>
              {editor && editor.mode === 'add' ? (
                <RowEditor key="add" mode="add" row={null} uid="add-row" initialErrors={editor.errors} formError={editor.formError}
                  busy={busyRow === 'new'} patient={patient} onSave={saveEditor} onCancel={closeEditor} />
              ) : (
                <Button type="button" variant="ghost" onClick={() => openEditor('add', null)} id={ADD_BUTTON_ID} data-testid="review-add-row"
                  style={{ fontSize: '12px', padding: '8px 14px' }}>+ Add a missed result</Button>
              )}
            </div>
          )}

          <div style={{
            position: 'sticky', bottom: 0, zIndex: 5, marginTop: '14px', padding: '12px 14px',
            background: 'var(--bg-surface)', border: '1px solid var(--border)', borderRadius: '10px',
            boxShadow: '0 -4px 16px oklch(0.18 0.02 145 / 0.06)',
            display: 'flex', gap: '12px', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap',
          }}>
            <div style={{ minWidth: 0, flex: '1 1 220px' }}>
              <div id="confirm-help" style={{ fontSize: '13px', fontWeight: 700, color: ready ? TONE.ok : TONE.warn }}>
                <span aria-hidden="true">{ready ? '✓ ' : '◬ '}</span>{helper}
              </div>
              {confirmError && <div role="alert" style={{ marginTop: '4px', fontSize: '12px', color: TONE.danger, fontWeight: 600 }}>{confirmError}</div>}
            </div>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              {onCancel && <Button type="button" variant="ghost" onClick={onCancel} title="Your changes are saved. The report stays in the dashboard's review queue." style={{ fontSize: '12px', padding: '9px 14px' }}>Finish later</Button>}
              <Button type="button" data-testid="review-confirm" disabled={!ready || confirmBusy || !!busyRow}
                title={helper} aria-describedby="confirm-help" onClick={confirm} style={{ fontSize: '13px', padding: '9px 18px' }}>
                {confirmBusy ? 'Confirming…' : `Confirm ${plural(confirmable, 'result')}`}
              </Button>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}

window.ReviewScreen = ReviewScreen;

}
