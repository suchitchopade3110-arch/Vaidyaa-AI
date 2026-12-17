{

// report-analyzer.jsx — Report Analyzer (Phase 3)
// UX-17: Brief/Full toggle REMOVED - full explanation always shown
// UX-14: Patient history diff view
// UX-16: WebSocket with polling fallback
// UX-20: Drug interaction chips
// UX-19: Bias audit dashboard

const { useState, useRef, useEffect } = React;
const API_BASE = `${window.location.origin}/api/v1`;

// P2 review flow (plans/P2.md 3.5, 8.3): every report is read, reviewed by a clinician, and only then scored.
const REVIEW_FLOW_STEPS = [
  { label: 'Queued', desc: 'File received' },
  { label: 'Reading the report', desc: 'Text, tables and where each value sits on the page' },
  { label: 'Your review', desc: 'Check the flagged rows, then confirm' },
  { label: 'Scoring', desc: 'Lab engine on the confirmed rows only' },
];
const STEP_FOR_STATUS = { queued: 0, extracting: 1, awaiting_review: 2, scoring: 3, completed: 4 };

// Upload types and limits (plans/P2.md 4.8): .pdf 20 MB; .csv and images 10 MB.
const REPORT_FILE_LIMITS_MB = { '.pdf': 20, '.csv': 10, '.png': 10, '.jpg': 10, '.jpeg': 10 };
const REPORT_ACCEPT = Object.keys(REPORT_FILE_LIMITS_MB).join(',');

const getFlagColor = (flag) => {
  const f = (flag || '').toUpperCase();
  if (f.includes('CRITICAL') || f.includes('HIGH') || f === 'H') return 'oklch(0.65 0.20 25)';
  if (f.includes('LOW') || f.includes('ABNORMAL') || f === 'L') return 'oklch(0.65 0.20 25)';
  return 'oklch(0.46 0.19 145)';
};

function MiniLabel({ children, style = {} }) {
  return (
    <div style={{ fontSize: '11px', fontWeight: 700, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.08em', marginBottom: '10px', ...style }}>
      {children}
    </div>
  );
}

function ExplanationBlock({ brief, full }) {
  if (!brief && !full) return null;
  const text = full || brief;
  return (
    <div>
      <MiniLabel>Plain Language Summary</MiniLabel>
      <div style={{ fontSize: '14px', color: 'var(--text-primary)', lineHeight: 1.7, whiteSpace: 'pre-wrap', padding: '4px 0' }}>
        {text}
      </div>
    </div>
  );
}

function DrugInteractionChips({ medications = [] }) {
  const interactions = {
    'metformin + lisinopril': { severity: 'low', note: 'Monitor renal function' },
    'atorvastatin + amlodipine': { severity: 'low', note: 'Possible statin level increase' },
    'warfarin + aspirin': { severity: 'high', note: 'Increased bleeding risk' },
    'metformin + contrast media': { severity: 'high', note: 'Hold metformin before contrast' },
    'lisinopril + potassium': { severity: 'medium', note: 'Risk of hyperkalemia' },
    'digoxin + amiodarone': { severity: 'high', note: 'Digoxin toxicity risk' },
    'ssri + tramadol': { severity: 'high', note: 'Serotonin syndrome risk' },
    'warfarin + nsaid': { severity: 'high', note: 'Major bleeding risk' },
    'metformin + alcohol': { severity: 'medium', note: 'Lactic acidosis risk' },
    'statin + fibrate': { severity: 'medium', note: 'Myopathy risk' },
  };
  const meds = medications.map((item) => String(item?.name || item || '').toLowerCase());
  const detected = Object.entries(interactions)
    .filter(([pair]) => pair.split(' + ').every((drug) => meds.some((med) => med.includes(drug))))
    .map(([pair, info]) => ({ pair, ...info }));

  if (!detected.length) return null;
  const colors = { high: 'oklch(0.65 0.20 25)', medium: 'oklch(0.75 0.14 60)', low: 'oklch(0.46 0.19 145)' };
  return (
    <div style={{ marginTop: '12px' }}>
      <MiniLabel>Drug Interactions Detected</MiniLabel>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
        {detected.map((item, index) => {
          const color = colors[item.severity] || colors.low;
          return (
            <div key={index} style={{ display: 'flex', alignItems: 'center', gap: '10px', padding: '8px 12px', borderRadius: '6px', background: `${color}10`, border: `1px solid ${color}40` }}>
              <span style={{ fontSize: '11px', fontWeight: 800, color, background: `${color}20`, padding: '2px 7px', borderRadius: '3px', textTransform: 'uppercase', whiteSpace: 'nowrap' }}>{item.severity}</span>
              <span style={{ fontSize: '12px', color: 'var(--text-secondary)', flex: 1 }}>
                <strong style={{ color: 'var(--text-primary)' }}>{item.pair}</strong> - {item.note}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function DifferentialDxBlock({ ddx }) {
  const [open, setOpen] = useState(false);
  if (!ddx || ddx.verdict === 'insufficient_evidence') return null;
  const urgencyColor = { emergency: 'oklch(0.60 0.22 25)', urgent: 'oklch(0.65 0.20 25)', follow_up: 'oklch(0.75 0.14 60)', routine: 'oklch(0.46 0.19 145)' };
  const items = ddx.differentials || [];
  return (
    <Card style={{ borderLeft: '4px solid oklch(0.46 0.19 145)' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', cursor: 'pointer' }} onClick={() => setOpen((value) => !value)}>
        <MiniLabel style={{ marginBottom: 0 }}>Differential Diagnosis</MiniLabel>
        <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>{open ? 'Hide' : 'Show'} {items.length} diagnoses</span>
      </div>
      {open && (
        <div style={{ marginTop: '14px', display: 'flex', flexDirection: 'column', gap: '10px' }}>
          {items.map((item, index) => {
            const color = urgencyColor[item.urgency] || urgencyColor.routine;
            return (
              <div key={index} style={{ padding: '12px', background: 'var(--bg-elevated)', borderRadius: '8px', border: '1px solid var(--border)' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: '10px', flexWrap: 'wrap' }}>
                  <div>
                    <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--text-muted)', marginRight: '8px' }}>#{item.rank || index + 1}</span>
                    <strong style={{ fontSize: '14px', color: 'var(--text-primary)' }}>{item.diagnosis}</strong>
                    {item.icd10 && <span style={{ fontSize: '11px', color: 'var(--text-muted)', marginLeft: '8px', fontFamily: 'var(--font-mono)' }}>{item.icd10}</span>}
                  </div>
                  <div style={{ display: 'flex', gap: '6px', alignItems: 'center' }}>
                    <span style={{ fontSize: '11px', fontWeight: 800, color, background: `${color}18`, padding: '2px 8px', borderRadius: '3px', textTransform: 'uppercase' }}>{item.urgency || 'routine'}</span>
                    <span style={{ fontSize: '13px', fontWeight: 800, color: 'oklch(0.46 0.19 145)', fontFamily: 'var(--font-mono)' }}>{Math.round((item.confidence || 0) * 100)}%</span>
                  </div>
                </div>
                {!!item.supporting_evidence?.length && <div style={{ marginTop: '8px', fontSize: '12px', color: 'var(--text-muted)' }}>{item.supporting_evidence.join(' · ')}</div>}
                {!!item.recommended_tests?.length && <div style={{ marginTop: '6px', fontSize: '11px', color: 'oklch(0.75 0.14 60)' }}>Suggested: {item.recommended_tests.join(', ')}</div>}
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );
}

function PatientHistoryDiff({ comparison, history }) {
  const [open, setOpen] = useState(false);
  if (!comparison && (!history || !history.length)) return null;

  const labDeltas = comparison?.lab_deltas || [...(comparison?.worsened_values || []), ...(comparison?.improved_values || [])];
  const riskDelta = comparison?.risk_delta;
  const riskDirection = comparison?.risk_direction || comparison?.risk_trend?.trend || 'unchanged';
  const directionColor = (value) => value === 'up' || value === 'worsened' ? 'oklch(0.65 0.20 25)' : value === 'down' || value === 'improved' ? 'oklch(0.46 0.19 145)' : 'var(--text-muted)';
  const directionIcon = (value) => value === 'up' || value === 'worsened' ? '▲' : value === 'down' || value === 'improved' ? '▼' : '→';

  return (
    <Card>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', cursor: 'pointer' }} onClick={() => setOpen((value) => !value)}>
        <MiniLabel style={{ marginBottom: 0 }}>Patient History Comparison</MiniLabel>
        <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>{open ? 'Hide' : 'Show'} {history?.length || 0} prior reports</span>
      </div>
      {open && comparison && (
        <div style={{ marginTop: '14px' }}>
          <div style={{ display: 'flex', gap: '12px', marginBottom: '14px', flexWrap: 'wrap' }}>
            <div style={{ flex: 1, minWidth: '140px', padding: '10px', background: 'var(--bg-elevated)', borderRadius: '7px', border: '1px solid var(--border)', textAlign: 'center' }}>
              <div style={{ fontSize: '11px', color: 'var(--text-muted)', marginBottom: '4px' }}>Risk Change</div>
              <div style={{ fontSize: '22px', fontWeight: 900, color: directionColor(riskDirection), fontFamily: 'var(--font-mono)' }}>{riskDelta == null ? '--' : `${riskDelta > 0 ? '+' : ''}${riskDelta}`}</div>
            </div>
            <div style={{ flex: 1, minWidth: '140px', padding: '10px', background: 'var(--bg-elevated)', borderRadius: '7px', border: '1px solid var(--border)', textAlign: 'center' }}>
              <div style={{ fontSize: '11px', color: 'var(--text-muted)', marginBottom: '4px' }}>Trend</div>
              <div style={{ fontSize: '22px', color: directionColor(riskDirection) }}>{directionIcon(riskDirection)}</div>
              <div style={{ fontSize: '11px', fontWeight: 700, color: directionColor(riskDirection), textTransform: 'capitalize' }}>{riskDirection}</div>
            </div>
          </div>
          {!!labDeltas?.length && (
            <div style={{ overflowX: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
                <thead>
                  <tr style={{ borderBottom: '1px solid var(--border)' }}>
                    {['Test', 'Previous', 'Current', 'Change', 'Trend'].map((header) => (
                      <th key={header} style={{ padding: '6px 10px', textAlign: 'left', fontSize: '10px', fontWeight: 800, color: 'var(--text-muted)', textTransform: 'uppercase' }}>{header}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {labDeltas.slice(0, 8).map((item, index) => {
                    const trend = item.direction || item.trend || 'unchanged';
                    return (
                      <tr key={index} style={{ borderBottom: '1px solid var(--border)' }}>
                        <td style={{ padding: '7px 10px', fontWeight: 700, color: 'var(--text-primary)' }}>{item.test}</td>
                        <td style={{ padding: '7px 10px', fontFamily: 'var(--font-mono)', color: 'var(--text-muted)' }}>{item.previous ?? item.previous_value ?? '--'} {item.unit}</td>
                        <td style={{ padding: '7px 10px', fontFamily: 'var(--font-mono)', color: 'var(--text-primary)', fontWeight: 700 }}>{item.current ?? item.current_value ?? '--'} {item.unit}</td>
                        <td style={{ padding: '7px 10px', fontFamily: 'var(--font-mono)', color: directionColor(trend) }}>{item.delta != null ? `${item.delta > 0 ? '+' : ''}${item.delta}` : '--'}</td>
                        <td style={{ padding: '7px 10px', color: directionColor(trend), fontWeight: 800 }}>{directionIcon(trend)} {trend}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
          {comparison.summary && <div style={{ marginTop: '10px', fontSize: '12px', color: 'var(--text-muted)' }}>{comparison.summary}</div>}
        </div>
      )}
      {open && !comparison && !!history?.length && <div style={{ marginTop: '12px', fontSize: '12px', color: 'var(--text-muted)' }}>{history.length} prior report(s) found.</div>}
    </Card>
  );
}

function BiasAuditDashboard() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      const response = await apiFetch(`${API_BASE}/admin/bias-audit`);
      const payload = await response.json();
      if (!response.ok) throw new Error(apiErrorMessage(payload, 'Unable to load bias audit'));
      setData(payload);
    } catch (error) {
      setData({ error: error.message });
    } finally {
      setLoading(false);
    }
  };

  const AccBar = ({ label, value, overall }) => {
    const pct = Math.round((value || 0) * 100);
    const gap = Math.abs(pct - Math.round((overall || 0) * 100));
    const flagged = gap > 10;
    const color = flagged ? 'oklch(0.65 0.20 25)' : 'oklch(0.46 0.19 145)';
    return (
      <div style={{ marginBottom: '8px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
          <span style={{ fontSize: '12px', color: 'var(--text-secondary)' }}>{label}</span>
          <span style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color, fontWeight: 800 }}>{pct}% {flagged ? 'FLAG' : 'OK'}</span>
        </div>
        <div style={{ height: '5px', background: 'var(--bg-elevated)', borderRadius: '3px', overflow: 'hidden' }}>
          <div style={{ height: '100%', width: `${pct}%`, background: color, borderRadius: '3px' }} />
        </div>
      </div>
    );
  };

  return (
    <Card style={{ border: '1px solid oklch(0.75 0.14 60 / 0.4)' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', cursor: 'pointer' }} onClick={() => { setOpen((value) => !value); if (!open && !data) load(); }}>
        <MiniLabel style={{ marginBottom: 0 }}>Bias Audit Dashboard</MiniLabel>
        <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
          <span style={{ fontSize: '10px', background: 'oklch(0.75 0.14 60 / 0.15)', color: 'oklch(0.75 0.14 60)', padding: '2px 7px', borderRadius: '3px', fontWeight: 800 }}>ADMIN</span>
          <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>{open ? 'Hide' : 'Show'}</span>
        </div>
      </div>
      {open && (
        <div style={{ marginTop: '14px' }}>
          {loading && <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>Loading audit data...</div>}
          {data?.error && <div style={{ fontSize: '12px', color: 'oklch(0.65 0.20 25)' }}>Error: {data.error}</div>}
          {data && !data.error && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
              <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                Overall accuracy: <strong style={{ color: 'var(--text-primary)' }}>{Math.round((data.overall_metrics?.accuracy || 0) * 100)}%</strong> · {data.total_records} records · {data.audit_version}
              </div>
              {['gender_metrics', 'age_group_metrics', 'region_metrics'].map((groupKey) => (
                <div key={groupKey}>
                  <MiniLabel>{groupKey.replace('_metrics', '').replace('_', ' ')}</MiniLabel>
                  {Object.entries(data[groupKey] || {}).map(([group, metrics]) => (
                    <AccBar key={group} label={group} value={metrics.accuracy} overall={data.overall_metrics?.accuracy} />
                  ))}
                </div>
              ))}
              <div style={{ fontSize: '11px', color: 'oklch(0.75 0.14 60)', padding: '8px', background: 'oklch(0.75 0.14 60 / 0.08)', borderRadius: '6px' }}>
                FLAG = accuracy gap greater than 10% from overall and requires domain lead review.
              </div>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

// Where a confirmed value came from (FR-7.2): the same wording as the PDF's Source column (pdf_report.py).
function sourceLabel(row) {
  if (row.reviewStatus === 'added' || row.origin === 'manual') return 'Added by clinician';
  if (row.sourcePage != null) return `p. ${row.sourcePage}`;
  if (row.origin === 'csv') return Number.isInteger(row.rowIndex) ? `CSV row ${row.rowIndex + 1}` : 'CSV';
  return '';
}

// Engine flags as words with an arrow, so a flag is never told by colour alone.
function flagText(flag) {
  const f = String(flag || '').toUpperCase();
  const arrow = f.includes('HIGH') ? (f.includes('CRITICAL') ? '▲▲ ' : '▲ ') : f.includes('LOW') ? (f.includes('CRITICAL') ? '▼▼ ' : '▼ ') : '';
  return `${arrow}${f.replace(/_/g, ' ') || 'NORMAL'}`;
}

function SourceCell({ row }) {
  const label = sourceLabel(row);
  const tipId = `src-tip-${row.rowId || row.rowIndex || row.test}`;
  if (!label && row.confidence == null) return <span style={{ color: 'var(--text-muted)' }}>—</span>;
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', justifyContent: 'inherit' }}>
      {row.sourceText ? (
        <span className="src-tip" tabIndex={0} aria-describedby={tipId} data-testid="lab-source">
          {label || 'Source'}
          <span role="tooltip" id={tipId} className="src-tip-text">Read from: “{row.sourceText}”</span>
        </span>
      ) : (
        <span data-testid="lab-source">{label}</span>
      )}
      {row.origin !== 'manual' && row.confidence != null && <ConfidenceDot value={row.confidence} />}
      {row.reviewStatus === 'edited' && (
        <span data-testid="lab-edited" title="Changed by a clinician during review" style={{ fontSize: '11px', fontWeight: 700, color: TONE.info, whiteSpace: 'nowrap' }}>✎ edited</span>
      )}
    </span>
  );
}

function LabTable({ rows, anomalyMap = {} }) {
  const headers = ['Test', 'Result', 'Reference', 'Flag', 'Source'];
  return (
    <div className="lab-table-wrap">
      <table className="lab-table" role="table">
        <thead role="rowgroup">
          <tr role="row" style={{ borderBottom: '1px solid var(--border)' }}>
            {headers.map((header) => (
              <th key={header} role="columnheader" scope="col" style={{ fontSize: '11px', fontWeight: 800, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.05em' }}>{header}</th>
            ))}
          </tr>
        </thead>
        <tbody role="rowgroup">
          {rows?.map((row, index) => {
            const testKey = (row.test || row.name || '').toLowerCase().replace(/_/g, ' ').trim();
            const anomaly = anomalyMap[testKey];
            const reference = anomaly?.reference || row.reference || row.ref || '--';
            // The row's own engine flag first: an anomaly's severity word must never hide a CRITICAL flag.
            const flag = row.flag || anomaly?.severity || anomaly?.flag || 'NORMAL';
            const isAbnormal = anomaly?.status === 'ABNORMAL' || /HIGH|LOW|CRITICAL|ABNORMAL|POSITIVE/i.test(flag);
            const value = row.result ?? row.value ?? '--';
            return (
              <tr key={row.rowId || index} role="row" data-testid={`lab-row-${index}`} style={{ borderBottom: index < rows.length - 1 ? '1px solid var(--border)' : 'none' }}>
                <td role="cell" style={{ fontWeight: 700, color: 'var(--text-primary)' }}><span className="lab-cell-label">Test</span><span>{row.test || row.name}</span></td>
                <td role="cell" style={{ fontFamily: 'var(--font-mono)', color: isAbnormal ? getFlagColor(flag) : 'var(--text-primary)', fontWeight: isAbnormal ? 800 : 600 }}>
                  <span className="lab-cell-label">Result</span>
                  <span>{value}{row.unit ? <span style={{ fontWeight: 500, color: 'var(--text-secondary)' }}> {row.unit}</span> : null}</span>
                </td>
                <td role="cell" style={{ color: 'var(--text-muted)', fontFamily: 'var(--font-mono)', fontSize: '12px' }}><span className="lab-cell-label">Reference</span><span>{reference}</span></td>
                <td role="cell">
                  <span className="lab-cell-label">Flag</span>
                  <span style={{ fontSize: '10px', fontWeight: 800, fontFamily: 'var(--font-mono)', color: getFlagColor(flag), background: `${getFlagColor(flag)}18`, padding: '2px 7px', borderRadius: '3px', border: `1px solid ${getFlagColor(flag)}40`, whiteSpace: 'nowrap' }}>{flagText(flag)}</span>
                </td>
                <td role="cell" style={{ fontSize: '12px', color: 'var(--text-secondary)' }}><span className="lab-cell-label">Source</span><SourceCell row={row} /></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// Critical values first, in words and with an icon (never colour alone).
function CriticalBanner({ alerts = [], rows = [] }) {
  const items = alerts.length
    ? alerts.map((a) => ({ test: a.test || a.analyte, value: a.value, unit: a.unit, direction: a.direction, message: a.message }))
    : rows.filter((r) => /CRITICAL/i.test(r.flag || '')).map((r) => ({ test: r.test, value: r.result, unit: r.unit, direction: r.flag }));
  if (!items.length) return null;
  // engine alerts say "above"/"below" (the critical limit); row flags say CRITICAL_HIGH/CRITICAL_LOW
  const dir = (d) => (/high|above/i.test(d || '') ? 'critically high' : /low|below/i.test(d || '') ? 'critically low' : 'critical');
  return (
    <div role="alert" data-testid="critical-banner" style={{ padding: '14px 16px', borderRadius: '10px', border: '2px solid oklch(0.60 0.20 25)', background: 'oklch(0.65 0.20 25 / 0.08)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '14px', fontWeight: 800, color: TONE.danger }}>
        <span aria-hidden="true">‼</span> Critical result{items.length === 1 ? '' : 's'}: verify and act per your critical-value policy
      </div>
      <ul style={{ margin: '8px 0 0', paddingLeft: '22px', fontSize: '13px', color: 'var(--text-primary)', lineHeight: 1.6 }}>
        {items.map((item, i) => (
          <li key={i}>
            <strong>{item.test}</strong> {item.value != null ? `${item.value}${item.unit ? ` ${item.unit}` : ''}` : ''} — {dir(item.direction)}
            {item.message ? <span style={{ color: 'var(--text-secondary)' }}> ({item.message})</span> : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

function ShapRow({ factor, score }) {
  const safeScore = Number(score || 0);
  const pct = Math.min(100, Math.abs(safeScore) * 100);
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginBottom: '8px' }}>
      <div style={{ fontSize: '12px', color: 'var(--text-secondary)', width: '180px', flexShrink: 0 }}>{factor}</div>
      <div style={{ flex: 1, height: '7px', background: 'var(--bg-elevated)', borderRadius: '4px', overflow: 'hidden' }}>
        <div style={{ height: '100%', width: `${pct}%`, background: 'oklch(0.46 0.19 145)', borderRadius: '4px', transition: 'width 0.9s ease' }} />
      </div>
      <div style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'oklch(0.46 0.19 145)', width: '38px', textAlign: 'right' }}>{safeScore.toFixed(2)}</div>
    </div>
  );
}

function normalizeShap(payload) {
  const raw = payload.shap_top_factors || payload.risk_factors || payload.shap_values || [];
  if (Array.isArray(raw)) {
    return raw.map((item) => ({
      factor: item?.feature || item?.factor || item?.condition || String(item || 'Unknown'),
      score: item?.shap ?? item?.score ?? item?.value ?? 0,
    }));
  }
  return Object.entries(raw || {}).map(([factor, score]) => ({ factor, score }));
}

function processPayload(payload, reportType) {
  const entities = payload.extracted_entities || {};
  const risk = payload.risk_score || 0;
  const rawLabValues = entities.lab_values || payload.lab_values || {};
  const labRows = Array.isArray(rawLabValues)
    ? rawLabValues.map((item) => ({
        name: item.field || item.test || item.name,
        test: item.test || item.field || item.name,
        value: item.result ?? item.value ?? '--',
        result: item.result ?? item.value ?? '--',
        unit: item.unit || '',
        ref: item.reference,
        reference: item.reference,
        flag: item.flag || 'NORMAL',
        // provenance of the confirmed row (FR-7.2; scoring.py carries it into lab_values)
        rowId: item.row_id || null,
        rowIndex: item.row_index,
        reviewStatus: item.review_status || '',
        origin: item.origin || '',
        sourcePage: item.source_page ?? null,
        sourceText: item.source_text || '',
        confidence: item.confidence ?? null,
      }))
    : Object.entries(rawLabValues || {}).map(([key, value]) => ({
        name: key,
        test: key,
        value: value?.value ?? value ?? '--',
        result: value?.value ?? value ?? '--',
        ref: value?.ref || '--',
        reference: value?.reference || value?.ref || '--',
        flag: value?.flag || 'NORMAL',
      }));

  return {
    status: payload.status || 'complete',
    riskScore: risk > 1 ? Math.round(risk) : Math.round(risk * 100),
    riskLabel: payload.risk_level || payload.risk_label || (risk > 80 ? 'High' : risk > 50 ? 'Moderate' : 'Low'),
    conditions: entities.conditions || [],
    medications: entities.medications || [],
    labValues: labRows,
    criticalAlerts: Array.isArray(payload.critical_alerts) ? payload.critical_alerts : [],
    anomalies: payload.anomalies || [],
    shap: normalizeShap(payload),
    citations: (payload.sources || payload.source_citations || []).map((item) => ({
      title: item.title || item.source_id || item.pattern || 'Evidence',
      source: item.source || item.url || '',
      snippet: item.snippet || item.excerpt || item.text || '',
    })),
    explanation: payload.explanation_full || payload.rag_explanation ||
                 payload.explanation_brief || payload.plain_language_summary ||
                 payload.explanation || '',
    differential: payload.differential_diagnosis || null,
    ensemble: payload.ensemble_details || null,
    history_comparison: payload.history_comparison || null,
    patient_history: payload.patient_history || [],
    qr_token: payload.qr_token || null,
    qr_available: payload.qr_available || false,
    reportType,
  };
}

// Model/version string for clinician sign-off (backend caps it at 200 chars).
function reportModelVersions(result) {
  const used = result?.ensemble?.models_used;
  if (Array.isArray(used) && used.length) return used.join(',');
  if (typeof used === 'string' && used) return used;
  return '';
}

// Returns an error string for the optional age field, or '' when valid/empty.
function validateAge(raw) {
  const v = String(raw || '').trim();
  if (!v) return '';
  if (!/^\d+$/.test(v)) return 'Age must be a whole number of years.';
  const n = Number(v);
  if (n < 0 || n > 120) return 'Age must be between 0 and 120.';
  return '';
}

// Optional sex + age, used by the backend for sex/age-specific reference ranges.
// Same label/input styling as PatientIdField in shared.jsx.
function PatientDemographicsFields({ sex, onSexChange, age, onAgeChange, ageError }) {
  const labelStyle = { fontSize: '12px', fontWeight: 600, color: 'var(--text-secondary)', display: 'block', marginBottom: '6px', textTransform: 'uppercase', letterSpacing: '0.05em' };
  const optionalStyle = { color: 'var(--text-muted)', fontWeight: 400, textTransform: 'none', letterSpacing: 0 };
  const errorColor = 'oklch(0.65 0.20 25)';
  return (
    <div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '16px', alignItems: 'flex-start' }}>
        <div style={{ flex: '1 1 260px', minWidth: 0 }}>
          <label style={labelStyle}>Sex <span style={optionalStyle}>(optional)</span></label>
          <SegmentedControl
            options={[{ value: 'female', label: 'Female' }, { value: 'male', label: 'Male' }, { value: '', label: 'Not specified' }]}
            value={sex}
            onChange={onSexChange}
          />
        </div>
        <div style={{ flex: '1 1 160px', minWidth: 0 }}>
          <label htmlFor="report-patient-age" style={labelStyle}>Age (years) <span style={optionalStyle}>(optional)</span></label>
          <input
            id="report-patient-age"
            type="text" inputMode="numeric" value={age}
            onChange={e => onAgeChange(e.target.value)}
            placeholder="e.g. 42"
            aria-invalid={ageError ? 'true' : 'false'}
            style={{
              width: '100%', background: 'var(--bg-elevated)', border: `1px solid ${ageError ? errorColor : 'var(--border)'}`,
              borderRadius: '6px', padding: '9px 12px', color: 'var(--text-primary)',
              fontSize: '13px', fontFamily: 'var(--font-mono)', outline: 'none',
              transition: 'border-color 0.2s', boxSizing: 'border-box',
            }}
            onFocus={e => { if (!ageError) e.target.style.borderColor = 'oklch(0.46 0.19 145)'; }}
            onBlur={e => { e.target.style.borderColor = ageError ? errorColor : 'var(--border)'; }}
          />
          {ageError && <div style={{ fontSize: '12px', color: errorColor, marginTop: '6px', fontWeight: 500 }}>{ageError}</div>}
        </div>
      </div>
      <div style={{ fontSize: '11px', color: 'var(--text-muted)', marginTop: '10px' }}>
        Used to pick sex- and age-specific reference ranges when the report doesn't print its own.
      </div>
    </div>
  );
}

// Phases (plans/P2.md 8.3): idle -> running (queued/extracting) -> review -> scoring -> done; `error` when the job
// failed or its result cannot be shown. `resumeJobId` (from the dashboard) starts from the job's stored status.
function ReportAnalyzer({ resumeJobId, onNavigate }) {
  const [reportType, setReportType] = useState('lab');
  const [file, setFile] = useState(null);
  const [fileError, setFileError] = useState('');
  const [patientId, setPatientId] = useState('');
  const [patientSex, setPatientSex] = useState(''); // '' = not specified
  const [patientAge, setPatientAge] = useState('');
  const ageError = validateAge(patientAge);
  const [phase, setPhase] = useState(resumeJobId ? 'resuming' : 'idle');
  const [jobStatus, setJobStatus] = useState('');
  const [stepLabel, setStepLabel] = useState('');
  const [result, setResult] = useState(null);
  const [elapsed, setElapsed] = useState(0);
  const [serverJobId, setServerJobId] = useState(resumeJobId || '');
  const [jobError, setJobError] = useState(null);       // {message, canReopen}
  const [reopening, setReopening] = useState(false);
  const timerRef = useRef(null);
  const wsRef = useRef(null);
  const pollRef = useRef(null);
  const watchRef = useRef(0);                            // bumps on every new watch; stale sockets/polls stop
  const phaseRef = useRef(phase);
  phaseRef.current = phase;

  const validateFile = (item) => {
    const dot = item.name.lastIndexOf('.');
    const ext = dot >= 0 ? item.name.slice(dot).toLowerCase() : '';
    const limit = REPORT_FILE_LIMITS_MB[ext];
    if (!limit) { setFileError(`Invalid type "${ext || item.name}". Accepted: .pdf, .csv, .png, .jpg, .jpeg`); return false; }
    if (item.size === 0) { setFileError('File is empty.'); return false; }
    if (item.size > limit * 1024 * 1024) { setFileError(`File exceeds the ${limit} MB limit for ${ext} files.`); return false; }
    setFileError('');
    return true;
  };
  const handleFile = (item) => { if (validateFile(item)) setFile(item); };

  const startTimer = () => {
    clearInterval(timerRef.current);
    timerRef.current = setInterval(() => setElapsed((value) => value + 1), 1000);
  };

  const stopWatching = () => {
    watchRef.current += 1;
    clearTimeout(pollRef.current);
    if (wsRef.current) {
      try { wsRef.current.close(); } catch (error) {}
      wsRef.current = null;
    }
  };

  useEffect(() => () => {
    stopWatching();
    clearInterval(timerRef.current);
  }, []);

  const fail = (message, canReopen = false) => {
    stopWatching();
    clearInterval(timerRef.current);
    setJobError({ message: message || 'The analysis failed.', canReopen });
    setPhase('error');
  };

  // jobStatus is the outer job state; the inner result's own status field is only a fallback.
  const finishResult = (payload, status) => {
    clearInterval(timerRef.current);
    const processed = processPayload(payload || {}, reportType);
    processed.status = resolveResultStatus(payload, status);
    setResult(processed);
    setJobStatus('completed');
    setPhase('done');
  };

  // The confirmed result, read only through the S1 gate (409 until the job completed from a confirmed review).
  const fetchResult = async (jobId) => {
    try {
      const response = await apiFetch(`${API_BASE}/analyze/report/report/result/${encodeURIComponent(jobId)}`);
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) { fail(apiErrorMessage(payload, `The result could not be loaded (${response.status}).`)); return; }
      finishResult(payload, 'completed');
    } catch (error) {
      fail('The result could not be loaded. Check the connection and try again.');
    }
  };

  // One status message (WebSocket or GET /jobs/{id}); true when the job reached a state the UI acts on.
  const onStatus = (payload, jobId) => {
    const status = String(payload.status || '').toLowerCase();
    if (status && status !== 'error') setJobStatus(status);
    if (payload.step) setStepLabel(payload.step);
    if (status === 'awaiting_review') {
      stopWatching();
      clearInterval(timerRef.current);
      setPhase('review');
      return true;
    }
    if (status === 'completed') {
      stopWatching();
      if (payload.result_unavailable) fail(payload.result_unavailable.message);
      else fetchResult(jobId);
      return true;
    }
    if (['failed', 'low_quality', 'failure', 'error'].includes(status)) {
      fail(payload.error || 'The analysis failed.', phaseRef.current === 'scoring');
      return true;
    }
    return false;
  };

  const poll = (jobId, token) => {
    const tick = async () => {
      if (token !== watchRef.current) return;
      try {
        const response = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(jobId)}`);
        const payload = await response.json().catch(() => ({}));
        if (token !== watchRef.current) return;
        if (!response.ok) { fail(apiErrorMessage(payload, `Status check failed (${response.status}).`)); return; }
        if (onStatus(payload, jobId)) return;
      } catch (error) { /* network blip: keep polling */ }
      if (token === watchRef.current) pollRef.current = setTimeout(tick, 2000);
    };
    pollRef.current = setTimeout(tick, 1000);
  };

  // Follow a job until it needs the clinician or has finished: WebSocket, falling back to polling.
  const watchJob = (jobId) => {
    stopWatching();
    const token = watchRef.current;
    let settled = false;
    let ws;
    try {
      ws = openAuthWebSocket(`/ws/${encodeURIComponent(jobId)}`);
    } catch (error) {
      poll(jobId, token);
      return;
    }
    wsRef.current = ws;
    ws.onmessage = (event) => {
      if (token !== watchRef.current) return;
      try {
        settled = onStatus(JSON.parse(event.data), jobId) || settled;
      } catch (error) {
        console.error('WebSocket parse error:', error);
      }
    };
    const fallBack = () => {
      if (settled || token !== watchRef.current) return;
      settled = true;
      wsRef.current = null;
      poll(jobId, token);
    };
    ws.onerror = () => { try { ws.close(); } catch (error) {} fallBack(); };
    ws.onclose = fallBack;
  };

  useEffect(() => {
    if (!resumeJobId) return;
    (async () => {
      try {
        const response = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(resumeJobId)}`);
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) {
          fail(response.status === 404 ? 'This report was not found, or it is not yours.' : apiErrorMessage(payload, `Could not open the report (${response.status}).`));
          return;
        }
        const status = String(payload.status || '').toLowerCase();
        setJobStatus(status);
        if (status === 'awaiting_review') { setPhase('review'); return; }
        if (status === 'completed') { onStatus(payload, resumeJobId); return; }
        if (['failed', 'low_quality'].includes(status)) { fail(payload.error, true); return; }
        setPhase(status === 'scoring' ? 'scoring' : 'running');
        startTimer();
        watchJob(resumeJobId);
      } catch (error) {
        fail('Could not open the report. Check the connection and try again.');
      }
    })();
  }, [resumeJobId]);

  const handleSubmit = async () => {
    if (!file) { setFileError('Please upload a report file.'); return; }
    if (ageError) return;
    setPhase('running');
    setJobStatus('queued');
    setResult(null);
    setElapsed(0);
    setStepLabel('');
    setJobError(null);
    startTimer();
    try {
      const formData = new FormData();
      formData.append('file', file);
      formData.append('explanation_mode', 'full');
      if (patientId) formData.append('patient_id', patientId);
      // Omit when unknown: the backend treats missing sex/age as UNKNOWN.
      if (patientSex === 'female' || patientSex === 'male') formData.append('gender', patientSex);
      if (patientAge.trim()) formData.append('age', String(Number(patientAge.trim())));
      const response = await apiFetch(`${API_BASE}/analyze/report/${reportType}`, { method: 'POST', body: formData });
      if (!response.ok) {
        const errorPayload = await response.json().catch(() => ({}));
        throw new Error(apiErrorMessage(errorPayload, `API ${response.status}`));
      }
      const payload = await response.json();
      const reportId = payload.job_id || payload.id || payload.task_id;
      setServerJobId(reportId);
      watchJob(reportId);
    } catch (error) {
      clearInterval(timerRef.current);
      setFileError(error.message);
      setPhase('idle');
    }
  };

  const onReviewConfirmed = () => {
    setPhase('scoring');
    setJobStatus('scoring');
    setStepLabel('');
    setElapsed(0);
    startTimer();
    watchJob(serverJobId);
  };

  const reopenReview = async () => {
    if (!serverJobId || reopening) return;
    setReopening(true);
    try {
      const response = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(serverJobId)}/extraction/reopen`, { method: 'POST' });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) { setJobError({ message: apiErrorMessage(payload, 'This review cannot be reopened.'), canReopen: false }); return; }
      setJobError(null);
      setPhase('review');
    } catch (error) {
      setJobError({ message: 'The review could not be reopened. Try again.', canReopen: true });
    } finally {
      setReopening(false);
    }
  };

  const reset = () => {
    stopWatching();
    clearInterval(timerRef.current);
    setPhase('idle');
    setFile(null);
    setFileError('');
    setJobStatus('');
    setStepLabel('');
    setResult(null);
    setElapsed(0);
    setServerJobId('');
    setJobError(null);
  };

  const currentStep = STEP_FOR_STATUS[jobStatus] ?? (phase === 'scoring' ? 3 : 0);
  const anomalyMap = {};
  result?.anomalies?.forEach((item) => {
    const key = (item.test || item.field || '').toLowerCase().replace(/_/g, ' ').trim();
    if (key) anomalyMap[key] = item;
  });

  const progressCard = (title, badge, note) => (
    <div style={{ display: 'flex', gap: '20px', flexWrap: 'wrap' }}>
      <Card style={{ flex: '1', minWidth: 'min(240px, 100%)' }}><SectionLabel>Progress</SectionLabel><PipelineStepper steps={REVIEW_FLOW_STEPS} currentStep={currentStep} /></Card>
      <Card style={{ flex: '2', minWidth: 'min(260px, 100%)' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '14px', gap: '8px' }}><SectionLabel>{title}</SectionLabel><span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--text-muted)' }}>⏱ {elapsed}s</span></div>
        <StatusBadge status={badge} size="lg" />
        {stepLabel && <div role="status" style={{ marginTop: '8px', fontSize: '12px', color: 'oklch(0.46 0.19 145)', fontFamily: 'var(--font-mono)' }}>→ {stepLabel}</div>}
        <div style={{ marginTop: '14px', fontSize: '12px', color: 'var(--text-muted)', fontFamily: 'var(--font-mono)', overflowWrap: 'anywhere' }}>{serverJobId || 'Initializing...'}</div>
        {file && (
          <div style={{ marginTop: '12px', padding: '12px', background: 'var(--bg-elevated)', borderRadius: '7px', border: '1px solid var(--border)', fontSize: '13px', overflowWrap: 'anywhere' }}>
            <strong style={{ color: 'var(--text-primary)' }}>{file.name}</strong>
            <div style={{ marginTop: '4px', fontSize: '12px', color: 'var(--text-muted)' }}>{reportType} · {(file.size / 1024).toFixed(1)} KB</div>
          </div>
        )}
        <div style={{ marginTop: '12px', fontSize: '12px', color: 'var(--text-secondary)', lineHeight: 1.5 }}>{note}</div>
        <div style={{ marginTop: '14px' }}><Button type="button" variant="ghost" onClick={reset} style={{ fontSize: '12px', padding: '7px 14px' }}>Continue in the background</Button></div>
      </Card>
    </div>
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
      <div>
        <h1 style={{ fontSize: '22px', fontWeight: 800, color: 'var(--text-primary)', margin: 0 }}>Report Analyzer</h1>
        <p style={{ fontSize: '13px', color: 'var(--text-muted)', margin: '4px 0 0' }}>Lab panels, urinalysis, clinical notes and discharge summaries: read, reviewed by you, then scored</p>
      </div>

      {phase === 'idle' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <Card><SectionLabel>Report Type</SectionLabel><SegmentedControl ariaLabel="Report type" options={[{ value: 'lab', label: 'Lab Panel' }, { value: 'clinical', label: 'Clinical Note' }, { value: 'discharge', label: 'Discharge Summary' }]} value={reportType} onChange={setReportType} /></Card>
          <Card><SectionLabel>Upload Report</SectionLabel><FileUploadZone accept={REPORT_ACCEPT} acceptLabel="PDF up to 20 MB; CSV, PNG or JPG up to 10 MB" onFile={handleFile} file={file} error={fileError} /></Card>
          <Card style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
            <PatientIdField value={patientId} onChange={setPatientId} />
            <PatientDemographicsFields sex={patientSex} onSexChange={setPatientSex} age={patientAge} onAgeChange={setPatientAge} ageError={ageError} />
          </Card>
          <Button type="button" onClick={handleSubmit} disabled={!file || !!ageError}>▤ Analyze Report</Button>
          <MedicalDisclaimer />
        </div>
      )}

      {phase === 'resuming' && <div role="status" style={{ fontSize: '13px', color: 'var(--text-muted)' }}>Opening the report…</div>}

      {phase === 'running' && progressCard('Reading', jobStatus === 'extracting' ? 'extracting' : 'pending',
        'When reading finishes, the extracted results open here for your review. Nothing is scored before you confirm.')}

      {phase === 'review' && serverJobId && window.ReviewScreen && (
        <ReviewScreen jobId={serverJobId} onConfirmed={onReviewConfirmed}
          onCancel={() => { reset(); if (onNavigate) onNavigate('dashboard'); }} />
      )}

      {phase === 'scoring' && progressCard('Scoring', 'scoring', 'Scoring the results you confirmed. The result opens here when it is ready.')}

      {phase === 'error' && jobError && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <ApiErrorAlert message={jobError.message} />
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
            {jobError.canReopen && <Button type="button" onClick={reopenReview} disabled={reopening}>{reopening ? 'Reopening…' : 'Reopen the review'}</Button>}
            <Button type="button" variant="ghost" onClick={reset}>Upload a report</Button>
          </div>
        </div>
      )}

      {phase === 'done' && result && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <CriticalBanner alerts={result.criticalAlerts} rows={result.labValues} />
          <div style={{ display: 'flex', gap: '16px', alignItems: 'stretch', flexWrap: 'wrap' }}>
            <Card style={{ flex: 1, minWidth: 'min(300px, 100%)' }}>
              <ResultHeader status={result.status} jobId={serverJobId ? String(serverJobId).slice(0, 8) : ''} elapsed={elapsed} />
              <div style={{ marginTop: '16px', display: 'flex', gap: '14px', flexWrap: 'wrap' }}>
                <div style={{ flex: 1, minWidth: '160px', padding: '14px', background: 'var(--bg-elevated)', borderRadius: '8px', border: '1px solid var(--border)' }}>
                  <MiniLabel>Risk Score</MiniLabel>
                  <div style={{ fontSize: '32px', fontWeight: 900, fontFamily: 'var(--font-mono)', color: 'oklch(0.75 0.14 60)' }}>{result.riskScore}</div>
                  <div style={{ fontSize: '12px', color: 'oklch(0.75 0.14 60)', marginTop: '2px', fontWeight: 700 }}>{result.riskLabel}</div>
                  {result.ensemble?.model_scores && (
                    <div style={{ marginTop: '10px', fontSize: '10px', color: 'var(--text-muted)' }}>
                      {Object.entries(result.ensemble.model_scores).filter(([, value]) => value != null).map(([model, value]) => <div key={model}>▸ {model}: {Math.round(value)}</div>)}
                      <div style={{ marginTop: '4px', fontWeight: 800, color: result.ensemble.model_agreement === 'high' ? 'oklch(0.46 0.19 145)' : 'oklch(0.75 0.14 60)' }}>Agreement: {result.ensemble.model_agreement}</div>
                    </div>
                  )}
                </div>
                <div style={{ flex: 2, minWidth: '200px' }}>
                  <ConfidenceMeter value={result.riskScore} label="Overall Risk Score" />
                  <div style={{ marginTop: '14px' }}>
                    <MiniLabel>Active Conditions</MiniLabel>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>{result.conditions?.map((item, index) => <EntityChip key={index} label={item} type="condition" />)}</div>
                    <div style={{ marginTop: '10px', display: 'flex', flexWrap: 'wrap', gap: '6px' }}>{result.medications?.map((item, index) => <EntityChip key={index} label={item?.name || item} type="medication" />)}</div>
                    <DrugInteractionChips medications={result.medications || []} />
                  </div>
                </div>
              </div>
            </Card>
            {window.ReportQRWidget && <ReportQRWidget reportId={serverJobId} patientId={patientId} modelVersions={reportModelVersions(result)} />}
          </div>

          <Card><SectionLabel>Lab Values</SectionLabel><LabTable rows={result.labValues} anomalyMap={anomalyMap} /></Card>
          <PatientHistoryDiff comparison={result.history_comparison} history={result.patient_history} />
          <DifferentialDxBlock ddx={result.differential} />

          <div style={{ display: 'flex', gap: '16px', flexWrap: 'wrap' }}>
            <Card style={{ flex: 1, minWidth: 'min(240px, 100%)' }}>
              <SectionLabel>Anomalies Detected</SectionLabel>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                {result.anomalies?.map((item, index) => (
                  <div key={index} style={{ display: 'flex', gap: '10px', padding: '10px', background: 'oklch(0.65 0.20 25 / 0.07)', borderRadius: '6px', border: '1px solid oklch(0.65 0.20 25 / 0.25)' }}>
                    <span style={{ color: 'oklch(0.65 0.20 25)', fontSize: '13px', flexShrink: 0 }}>▲</span>
                    <span style={{ fontSize: '12px', color: 'var(--text-secondary)', lineHeight: 1.5 }}>
                      <strong style={{ color: 'oklch(0.65 0.20 25)' }}>{item.test || item.field}</strong>: {item.value} {item.unit}
                      <span style={{ color: 'var(--text-muted)' }}> (ref: {item.reference})</span> - {item.severity}
                      {item.clinical_meaning && <p style={{ margin: '6px 0 0', color: 'var(--text-muted)', fontSize: '11px' }}>{item.clinical_meaning}</p>}
                    </span>
                  </div>
                ))}
              </div>
            </Card>
            <Card style={{ flex: 1, minWidth: 'min(240px, 100%)' }}>
              <SectionLabel>SHAP Top Factors</SectionLabel>
              {result.shap?.length > 0 ? result.shap.map((item, index) => <ShapRow key={index} factor={item.factor} score={item.score} />) : <p style={{ color: 'var(--text-muted)', fontSize: '13px', fontStyle: 'italic', marginTop: '10px' }}>SHAP not applicable for this panel type.</p>}
            </Card>
          </div>

          {result.explanation && (
            <Card style={{ borderLeft: '4px solid oklch(0.46 0.19 145)', background: 'oklch(0.46 0.19 145 / 0.03)' }}>
              {result.riskScore > 80 && <div style={{ padding: '8px 12px', background: 'oklch(0.65 0.20 25 / 0.1)', color: 'oklch(0.65 0.20 25)', borderRadius: '6px', marginBottom: '12px', fontSize: '13px', fontWeight: 800, border: '1px solid oklch(0.65 0.20 25 / 0.3)' }}>HIGH URGENCY: Please review these findings with a medical professional as soon as possible.</div>}
              <ExplanationBlock brief={result.explanation} full={result.explanation} />
            </Card>
          )}

          <Card><CitationList citations={result.citations} /></Card>
          <BiasAuditDashboard />
          <MedicalDisclaimer />
          <Button type="button" variant="ghost" onClick={reset}>← New Report</Button>
        </div>
      )}
    </div>
  );
}

window.ReportAnalyzer = ReportAnalyzer;

}
