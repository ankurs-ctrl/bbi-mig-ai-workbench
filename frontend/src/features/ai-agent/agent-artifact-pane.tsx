'use client';

import { useEffect, useId, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { Tab, Tabs } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import WrapTextIcon from '@mui/icons-material/WrapText';
import OpenInFullIcon from '@mui/icons-material/OpenInFull';
import CloseFullscreenIcon from '@mui/icons-material/CloseFullscreen';
import { AiaBox, AiaButton, AiaIconButton, AiaInput, AiaSelect, AiaStack } from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';
import { SqlHighlight } from '@/components/sql/sql-highlight';
import type { AgentSqlArtifact } from '@/features/ai-agent/agent-artifact-text';
import { TARGET_STATUS_LABELS } from '@/features/ai-agent/agent-artifact-text';

export type AgentArtifactTab = 'research' | 'plan' | 'review' | 'sql' | 'results' | 'preview';
export type { AgentSqlArtifact } from '@/features/ai-agent/agent-artifact-text';

type AgentArtifactPaneProps = {
  pageMode: boolean;
  tab: AgentArtifactTab;
  onTabChange?: (tab: AgentArtifactTab) => void;
  onClose: () => void;
  plan: Record<string, unknown> | null;
  planContent: ReactNode;
  researchContent: ReactNode;
  researchText: string;
  hasResearch: boolean;
  sqlArtifact: AgentSqlArtifact | null;
  sqlArtifacts?: AgentSqlArtifact[];
  sqlActionDisabled: boolean;
  sqlActionBlockReason?: string | null;
  onSqlRevision: (sql: string, note: string, mappingName?: string) => void;
  onSqlReject: (reason: string, mappingName?: string) => void;
  reviewContent?: ReactNode;
  reviewIssueCount?: number;
};

function resultCells(rows: string[], configuredColumns: string[]) {
  const parsed = rows.map((row) => {
    try {
      const value: unknown = JSON.parse(row);
      if (value && typeof value === 'object' && !Array.isArray(value)) {
        const record = value as Record<string, unknown>;
        const cells = record.values;
        return cells && typeof cells === 'object' && !Array.isArray(cells)
          ? cells as Record<string, unknown> : record;
      }
    } catch {
      // Older run records stored Pydantic's `values={...}` representation.
    }
    const legacy = row.startsWith('values=') ? row.slice(7) : row;
    const cells: Record<string, unknown> = {};
    const pairs = /'((?:\\.|[^'\\])*)':\s*(None|True|False|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|-?\d+(?:\.\d+)?)/g;
    for (const match of legacy.matchAll(pairs)) {
      const raw = match[2];
      cells[match[1]] = raw === 'None' ? null : raw === 'True' ? true : raw === 'False' ? false
        : raw.startsWith("'") || raw.startsWith('"') ? raw.slice(1, -1).replace(/\\'/g, "'").replace(/\\"/g, '"')
          : Number(raw);
    }
    return Object.keys(cells).length ? cells : null;
  });
  const columns = configuredColumns.length ? configuredColumns : Array.from(
    new Set(parsed.flatMap((row) => Object.keys(row ?? {}))),
  );
  return { parsed, columns };
}

const PANE_WIDTH_KEY = 'aia:review-pane-width';
const DEFAULT_PANE_WIDTH = 620;

function clampPaneWidth(width: number) {
  if (typeof window === 'undefined') return width;
  return Math.max(360, Math.min(width, Math.max(360, Math.min(window.innerWidth * 0.72, window.innerWidth - 520))));
}

export function AgentArtifactPane({
  pageMode, tab, onTabChange, onClose, plan, planContent, researchContent, researchText, hasResearch, sqlArtifact, sqlArtifacts,
  sqlActionDisabled, sqlActionBlockReason,
  onSqlRevision, onSqlReject, reviewContent, reviewIssueCount,
}: AgentArtifactPaneProps) {
  const [wordWrap, setWordWrap] = useState(true);
  const [sqlMode, setSqlMode] = useState<'read' | 'edit' | 'reject'>('read');
  const [sqlDraft, setSqlDraft] = useState(sqlArtifact?.sql ?? '');
  const [sqlNote, setSqlNote] = useState('');
  const [copyStatus, setCopyStatus] = useState('');
  const [selectedSqlIndex, setSelectedSqlIndex] = useState(0);
  const [activeTab, setActiveTab] = useState<AgentArtifactTab>(tab);
  const workspaceId = useId();
  useEffect(() => { setActiveTab(tab); }, [tab]);
  const availableSqlArtifacts = sqlArtifacts?.length ? sqlArtifacts : sqlArtifact ? [sqlArtifact] : [];
  const activeSqlIndex = Math.max(0, Math.min(selectedSqlIndex, availableSqlArtifacts.length - 1));
  const activeSqlArtifact = availableSqlArtifacts[activeSqlIndex] ?? null;
  const selectMapping = (index: number) => {
    setSelectedSqlIndex(index);
    setSqlDraft(availableSqlArtifacts[index]?.sql ?? '');
    setSqlMode('read');
    setSqlNote('');
  };
  const [paneWidth, setPaneWidth] = useState(DEFAULT_PANE_WIDTH);
  const [expandedWidth, setExpandedWidth] = useState(false);
  useEffect(() => {
    const stored = Number(window.localStorage.getItem(PANE_WIDTH_KEY));
    if (Number.isFinite(stored) && stored >= 360) setPaneWidth(clampPaneWidth(stored));
  }, []);
  const beginResize = (event: MouseEvent<HTMLDivElement>) => {
    if (!pageMode) return;
    event.preventDefault();
    const originalWidth = paneWidth;
    const startX = event.clientX;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    const move = (next: globalThis.MouseEvent) => {
      setExpandedWidth(false);
      setPaneWidth(clampPaneWidth(originalWidth + startX - next.clientX));
    };
    const stop = (next: globalThis.MouseEvent) => {
      const width = clampPaneWidth(originalWidth + startX - next.clientX);
      setPaneWidth(width);
      window.localStorage.setItem(PANE_WIDTH_KEY, String(width));
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      window.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', stop);
    };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', stop);
  };
  const showingPlan = activeTab === 'plan';
  const showingResults = activeTab !== 'plan' && activeTab !== 'research';
  const tabs = [
    { value: 'results', label: 'Mappings' },
    { value: 'sql', label: 'SQL' },
    { value: 'preview', label: 'Preview' },
    { value: 'review', label: 'Review' },
    ...(plan || activeTab === 'plan' ? [{ value: 'plan', label: 'Plan' }] : []),
    ...(hasResearch || activeTab === 'research' ? [{ value: 'research', label: 'Research' }] : []),
  ];
  const panelContentRef = useRef<HTMLDivElement>(null);
  const preview = useMemo(
    () => resultCells(activeSqlArtifact?.previewRows ?? [], activeSqlArtifact?.previewColumns ?? []),
    [activeSqlArtifact],
  );

  const copyCurrent = async () => {
    const text = activeTab === 'sql' ? (sqlMode === 'edit' ? sqlDraft : activeSqlArtifact?.sql ?? '')
      : activeTab === 'research' ? researchText : panelContentRef.current?.innerText ?? '';
    try {
      await navigator.clipboard.writeText(text);
      setCopyStatus('Copied');
    } catch {
      setCopyStatus('Copy failed');
    }
  };

  return (
    <AiaBox component="aside" aria-label="Plan and results workspace" sx={{
      width: pageMode ? (expandedWidth ? 'min(72vw, calc(100vw - 520px))' : `${paneWidth}px`) : 'min(700px, 94vw)',
      minWidth: pageMode ? 360 : 0,
      flexShrink: 0,
      display: 'flex', flexDirection: 'column', minHeight: 0, overflow: 'hidden',
      position: pageMode ? 'relative' : 'fixed',
      top: pageMode ? undefined : 0, right: pageMode ? undefined : 0, bottom: pageMode ? undefined : 0,
      zIndex: pageMode ? 'auto' : 1500,
      backgroundColor: '#fff', borderLeft: '1px solid #dbe2ea',
      boxShadow: pageMode ? '-8px 0 24px rgba(15,23,42,0.05)' : '-18px 0 48px rgba(15,23,42,0.18)',
      '@media (max-width: 1100px)': { position: 'fixed', top: 0, right: 0, bottom: 0, zIndex: 1500, width: 'min(700px, 94vw)', minWidth: 0 },
    }}>
      {pageMode ? <AiaBox role="separator" aria-orientation="vertical" aria-label="Resize results workspace" aria-valuenow={paneWidth} aria-valuemin={360} aria-valuemax={Math.round(typeof window === 'undefined' ? 1200 : window.innerWidth * 0.72)} tabIndex={0} onMouseDown={beginResize} onKeyDown={(event: React.KeyboardEvent) => {
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
        event.preventDefault();
        const width = clampPaneWidth(paneWidth + (event.key === 'ArrowLeft' ? 24 : -24));
        setPaneWidth(width);
        setExpandedWidth(false);
        window.localStorage.setItem(PANE_WIDTH_KEY, String(width));
      }} sx={{ position: 'absolute', top: 0, left: -4, bottom: 0, width: 8, zIndex: 2, cursor: 'col-resize', '&:hover': { backgroundColor: '#bfdbfe' }, '&:focus-visible': { outline: '2px solid #2563eb' }, '@media (max-width: 1100px)': { display: 'none' } }} /> : null}
      <AiaStack direction="row" sx={{ px: 1.75, py: 1, alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid #e2e8f0', minHeight: 53, flexShrink: 0 }}>
        <AiaBox>
          <AiaText sx={{ fontSize: 15, fontWeight: 650, color: '#0f172a' }}>{showingPlan ? 'Plan' : activeTab === 'research' ? 'Research' : 'Results'}</AiaText>
        </AiaBox>
        <AiaStack direction="row" spacing={0.25} sx={{ alignItems: 'center' }}>
          {pageMode ? <AiaIconButton size="small" aria-label={expandedWidth ? 'Restore review workspace width' : 'Expand review workspace'} title={expandedWidth ? 'Restore width' : 'Expand'} onClick={() => setExpandedWidth((current) => !current)}><AiaBox component={expandedWidth ? CloseFullscreenIcon : OpenInFullIcon} sx={{ fontSize: 17 }} /></AiaIconButton> : null}
          <AiaIconButton size="small" aria-label={wordWrap ? 'Turn word wrap off' : 'Turn word wrap on'} title={wordWrap ? 'Turn word wrap off' : 'Turn word wrap on'} aria-pressed={wordWrap} onClick={() => setWordWrap((current) => !current)} sx={{ color: wordWrap ? '#2563eb' : '#64748b' }}><WrapTextIcon fontSize="small" /></AiaIconButton>
          <AiaIconButton size="small" aria-label="Copy content" title="Copy content" onClick={() => void copyCurrent()}><ContentCopyIcon sx={{ fontSize: 18 }} /></AiaIconButton>
          <AiaIconButton size="small" aria-label="Close review workspace" title="Close" onClick={onClose}><CloseIcon fontSize="small" /></AiaIconButton>
        </AiaStack>
      </AiaStack>
      <Tabs value={activeTab} onChange={(_, value: AgentArtifactTab) => { setActiveTab(value); onTabChange?.(value); }}
        aria-label="Results workspace tabs" variant="scrollable" scrollButtons="auto" allowScrollButtonsMobile
        sx={{ flexShrink: 0, minHeight: 44, borderBottom: '1px solid #e2e8f0', '& .MuiTabs-indicator': { backgroundColor: 'var(--aia-button-color)' } }}>
        {tabs.map(({ value, label }) => <Tab key={value} value={value} label={label}
          id={`${workspaceId}-tab-${value}`} aria-controls={`${workspaceId}-panel-${value}`} data-testid={`artifact-tab-${value}`}
          sx={{ minWidth: 64, px: 1.25, minHeight: 44, textTransform: 'none', '&.Mui-selected': { color: 'var(--aia-button-color)' } }} />)}
      </Tabs>
      {availableSqlArtifacts.length > 0 && showingResults ? <AiaBox data-testid="artifact-mapping-selector" sx={{ px: 2, py: 1, flexShrink: 0, minWidth: 0, borderBottom: '1px solid #e2e8f0' }}>
        <AiaSelect label="Mapping" value={String(activeSqlIndex)} menuMatchAnchor
          options={availableSqlArtifacts.map((artifact, index) => ({ value: String(index), label: artifact.mappingName || `Mapping ${index + 1}` }))}
          onChange={value => selectMapping(Number(Array.isArray(value) ? value[0] : value))} />
      </AiaBox> : null}
      {copyStatus ? <AiaText role="status" sx={{ px: 2, pt: 0.5, fontSize: 11, color: copyStatus === 'Copied' ? '#047857' : '#b91c1c' }}>{copyStatus}</AiaText> : null}

      {tabs.filter(({ value }) => value !== activeTab).map(({ value }) => <AiaBox key={value} role="tabpanel" hidden
        id={`${workspaceId}-panel-${value}`} aria-labelledby={`${workspaceId}-tab-${value}`} />)}
      <AiaBox ref={panelContentRef} role="tabpanel" tabIndex={0} id={`${workspaceId}-panel-${activeTab}`}
        aria-labelledby={`${workspaceId}-tab-${activeTab}`} data-testid={`artifact-panel-${activeTab}`}
        sx={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0, overflow: 'auto', overflowWrap: 'anywhere' }}>
      {activeTab === 'results' ? <AiaBox sx={{ p: 2 }}>
        <AiaText component="h2" sx={{ m: 0, mb: 1, fontSize: 14, fontWeight: 700 }}>Proposed mappings ({availableSqlArtifacts.length})</AiaText>
        {availableSqlArtifacts.length ? <AiaStack component="ul" spacing={1} sx={{ m: 0, p: 0, listStyle: 'none' }}>
          {availableSqlArtifacts.map((artifact, index) => <AiaBox component="li" key={`${artifact.mappingName}-${index}`}>
            <AiaButton variant="outlined" aria-pressed={activeSqlIndex === index} onClick={() => selectMapping(index)}
              sx={{ width: '100%', minWidth: 0, display: 'block', textAlign: 'left', textTransform: 'none', whiteSpace: 'normal', overflowWrap: 'anywhere', p: 1.25,
                borderColor: activeSqlIndex === index ? 'var(--aia-button-color)' : '#e2e8f0', backgroundColor: activeSqlIndex === index ? '#f8fafc' : '#fff' }}>
              <AiaText component="span" sx={{ display: 'block', fontSize: 13, fontWeight: 700 }}>{artifact.mappingName || `Mapping ${index + 1}`}</AiaText>
              {artifact.targetTable ? <AiaText component="span" sx={{ display: 'block', fontSize: 11, color: '#64748b' }}>{artifact.targetTable}</AiaText> : null}
              <AiaText component="span" sx={{ display: 'block', mt: 0.5, fontSize: 12, color: '#475569' }}>
                {TARGET_STATUS_LABELS[artifact.status ?? ''] ?? (artifact.sql ? 'SQL generated' : 'Not mapped')}
                {artifact.mappedCount || artifact.unresolvedCount
                  ? ` · ${artifact.mappedCount} mapped · ${artifact.unresolvedCount} unresolved · ${Math.round(100 * artifact.mappedCount / (artifact.mappedCount + artifact.unresolvedCount))}% coverage`
                  : ' · Coverage not reported'}
              </AiaText>
              {artifact.reason || artifact.error ? <AiaText component="span" sx={{ display: 'block', mt: 0.5, fontSize: 12, color: '#92400e' }}>{artifact.reason || artifact.error}</AiaText> : null}
            </AiaButton>
          </AiaBox>)}
        </AiaStack> : <AiaText sx={{ fontSize: 13, color: '#64748b' }}>No mapping results are available for this run yet. Check Review or Research for findings.</AiaText>}
      </AiaBox> : null}
      {showingPlan && !plan ? <AiaText sx={{ p: 2 }}>No plan is available for this run.</AiaText> : null}
      {showingPlan && plan ? <>
        <AiaBox role="region" aria-label="Migration plan" sx={{ flex: 1, minHeight: 0, overflow: 'auto', p: 1.5, '& pre': { whiteSpace: wordWrap ? 'pre-wrap !important' : 'pre !important', overflowWrap: wordWrap ? 'anywhere !important' : 'normal !important' } }}>
          {planContent}
        </AiaBox>
      </> : null}

      {activeTab === 'research' ? <AiaBox sx={{ p: 2 }}>{hasResearch ? researchContent : <AiaText>No research is available for this run.</AiaText>}</AiaBox> : null}
      {activeTab === 'review' ? <AiaBox role="region" aria-label="Result details" sx={{ p: 2 }}>
        <AiaText component="h2" sx={{ m: 0, mb: 1, fontSize: 14, fontWeight: 700 }}>Review findings</AiaText>
        {reviewIssueCount === 0 || !reviewContent ? <AiaText sx={{ mb: 1, fontSize: 13, color: '#64748b' }}>No open review issues were reported. Check each mapping's SQL and preview status before using its draft.</AiaText> : null}
        {activeSqlArtifact?.reason || activeSqlArtifact?.error ? <AiaText sx={{ mb: 1, fontSize: 13, color: '#92400e' }}>{activeSqlArtifact.mappingName}: {activeSqlArtifact.reason || activeSqlArtifact.error}</AiaText> : null}
        {reviewContent}
      </AiaBox> : null}
      {activeTab === 'sql' && !activeSqlArtifact ? <AiaText sx={{ p: 2 }}>No SQL is available for this run yet.</AiaText> : null}
      {activeTab === 'sql' && activeSqlArtifact && !activeSqlArtifact.sql ? <AiaBox role="region" aria-label="Target status" sx={{ flex: 1, minHeight: 0, overflow: 'auto', p: 2 }}>
        <AiaText sx={{ fontSize: 13, fontWeight: 700, mb: 0.75 }}>
          {activeSqlArtifact.mappingName} · {TARGET_STATUS_LABELS[activeSqlArtifact.status ?? ''] ?? 'Not mapped'}
        </AiaText>
        <AiaText sx={{ fontSize: 12, color: '#475569' }}>
          {activeSqlArtifact.reason || activeSqlArtifact.error || 'No SQL was generated for this target.'}
        </AiaText>
      </AiaBox> : null}
      {activeTab === 'sql' && activeSqlArtifact && activeSqlArtifact.sql ? <>
        <AiaStack direction="row" spacing={1} sx={{ px: 1.75, py: 1, alignItems: 'center', borderBottom: '1px solid #e2e8f0', flexWrap: 'wrap' }}>
          <AiaText sx={{ fontSize: 11, fontWeight: 700, color: activeSqlArtifact.compileValid ? '#047857' : '#b45309' }}>Compile {activeSqlArtifact.compileValid ? 'passed' : 'not passed'}</AiaText>
          <AiaText sx={{ fontSize: 11, color: '#94a3b8' }}>·</AiaText>
          <AiaText sx={{ fontSize: 11, fontWeight: 700, color: activeSqlArtifact.previewValid ? '#047857' : '#b45309' }}>Preview {activeSqlArtifact.previewValid ? 'passed' : 'not passed'}</AiaText>
          {activeSqlArtifact.mappedCount || activeSqlArtifact.unresolvedCount ? <AiaText sx={{ fontSize: 11, color: '#64748b' }}>· {activeSqlArtifact.mappedCount} mapped · {activeSqlArtifact.unresolvedCount} unresolved</AiaText> : null}
          {activeSqlArtifact.error && !activeSqlArtifact.previewValid ? <AiaText sx={{ fontSize: 11, color: '#b91c1c', flexBasis: '100%' }}>{activeSqlArtifact.error}</AiaText> : null}
        </AiaStack>
        {sqlMode === 'edit' ? <AiaBox component="textarea" aria-label="Edit SQL preview" value={sqlDraft} onChange={(event: React.ChangeEvent<HTMLTextAreaElement>) => setSqlDraft(event.target.value)} wrap={wordWrap ? 'soft' : 'off'} sx={{ flex: '1 0 240px', minHeight: 240, boxSizing: 'border-box', width: '100%', p: 2, resize: 'none', outline: 'none', border: 0, backgroundColor: '#0b1220', color: '#e5e7eb', fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 12, lineHeight: 1.65, whiteSpace: wordWrap ? 'pre-wrap' : 'pre', overflowWrap: wordWrap ? 'anywhere' : 'normal' }} /> : <AiaBox role="region" aria-label="Generated SQL" sx={{ flex: '1 0 240px', minHeight: 240, overflow: 'auto', backgroundColor: '#0b1220' }}>
          <AiaBox component="pre" sx={{ m: 0, p: 2, width: wordWrap ? '100%' : 'max-content', minWidth: '100%', color: '#e5e7eb', fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 12, lineHeight: 1.65 }}>
            {activeSqlArtifact.sql.split('\n').map((line, index) => <AiaBox key={index} sx={{ display: 'grid', gridTemplateColumns: '35px minmax(0, 1fr)' }}>
              <AiaBox component="span" aria-hidden sx={{ pr: 1, mr: 1, textAlign: 'right', color: '#64748b', borderRight: '1px solid #334155', userSelect: 'none' }}>{index + 1}</AiaBox>
              <AiaBox component="code" sx={{ whiteSpace: wordWrap ? 'pre-wrap' : 'pre', overflowWrap: wordWrap ? 'anywhere' : 'normal' }}><SqlHighlight text={line || ' '} /></AiaBox>
            </AiaBox>)}
          </AiaBox>
        </AiaBox>}
        {sqlMode !== 'read' ? <AiaBox sx={{ px: 1.5, pt: 1, borderTop: '1px solid #e2e8f0' }}><AiaInput multiline minRows={2} value={sqlNote} onChange={setSqlNote} placeholder={sqlMode === 'reject' ? 'Why should this SQL be rejected?' : 'Explain any changes or validation concerns (optional)'} sx={{ '& .MuiInputBase-input': { fontSize: 13, lineHeight: 1.5 }, '& .MuiInputBase-input::placeholder': { fontSize: 13, opacity: 1, color: '#94a3b8' } }} /></AiaBox> : null}
        <AiaStack direction="row" spacing={0.75} sx={{ p: 1.5, borderTop: sqlMode === 'read' ? '1px solid #e2e8f0' : undefined, alignItems: 'center', flexWrap: 'wrap', rowGap: 0.75 }}>
          {sqlMode === 'read' ? <>
            <AiaButton size="small" variant="outlined" onClick={() => { setSqlDraft(activeSqlArtifact.sql); setSqlMode('edit'); }} sx={{ textTransform: 'none' }}>Edit SQL</AiaButton>
            <AiaButton size="small" variant="outlined" onClick={() => setSqlMode('reject')} sx={{ textTransform: 'none', color: '#b91c1c', borderColor: '#fecaca' }}>Reject SQL</AiaButton>
          </> : <>
            <AiaButton size="small" variant="contained" disabled={sqlActionDisabled || (sqlMode === 'edit' ? !sqlDraft.trim() || (sqlDraft === activeSqlArtifact.sql && !sqlNote.trim()) : !sqlNote.trim())} onClick={() => {
              if (sqlMode === 'edit') onSqlRevision(sqlDraft, sqlNote.trim(), activeSqlArtifact.mappingName);
              else onSqlReject(sqlNote.trim(), activeSqlArtifact.mappingName);
              setSqlMode('read'); setSqlNote('');
            }} sx={{ textTransform: 'none' }}>{sqlMode === 'edit' ? 'Request validation' : 'Send rejection'}</AiaButton>
            <AiaButton size="small" variant="text" onClick={() => { setSqlMode('read'); setSqlNote(''); setSqlDraft(activeSqlArtifact.sql); }} sx={{ textTransform: 'none' }}>Cancel</AiaButton>
          </>}
        </AiaStack>
        {sqlMode !== 'read' && sqlActionBlockReason ? <AiaText role="status" sx={{ px: 1.5, pb: 0.75, fontSize: 11.5, color: '#64748b' }}>{sqlActionBlockReason}</AiaText> : null}
        <AiaText sx={{ px: 1.5, pb: 1, fontSize: 10.5, color: '#64748b' }}>Edits and rejection feedback return to the agent for a new validated revision. The saved draft is not changed here.</AiaText>
      </> : null}

      {activeTab === 'results' && activeSqlArtifact?.sttmId ? (
        <AiaBox component="a" href={`/sttm/builder/${encodeURIComponent(activeSqlArtifact.sttmId)}/mapping`}
          sx={{ px: 1.75, py: 0.75, fontSize: 12, fontWeight: 700, color: '#1d4ed8' }}>
          Open saved mapping
        </AiaBox>
      ) : null}
      {activeTab === 'preview' && !activeSqlArtifact?.previewRows.length ? <AiaBox sx={{ p: 2 }}>
        <AiaText sx={{ fontSize: 13, fontWeight: 700 }}>{activeSqlArtifact?.previewValid ? 'Preview returned no rows.' : 'No sample preview is available.'}</AiaText>
        <AiaText sx={{ mt: 0.75, fontSize: 12, color: '#64748b' }}>{activeSqlArtifact?.error || activeSqlArtifact?.reason ||
          (!activeSqlArtifact?.sql ? 'SQL has not been generated for this mapping.' : !activeSqlArtifact.compileValid ? 'Preview is blocked until SQL compiles successfully.' : activeSqlArtifact.previewValid ? 'The saved bounded preview contains no sample rows.' : 'The preview did not pass or was not run. See Review for available findings.')}</AiaText>
      </AiaBox> : null}
      {activeTab === 'preview' && activeSqlArtifact?.previewRows.length ? <AiaBox role="region" aria-label="Sample results" sx={{ flex: 1, minHeight: 0, overflow: 'auto', p: 1.5 }}>
        {!activeSqlArtifact.previewValid ? <AiaText sx={{ mb: 1, fontSize: 12, color: '#92400e' }}>Preview did not pass. These are retained sample rows, not a validated result. {activeSqlArtifact.error}</AiaText> : null}
        <AiaText sx={{ fontSize: 12, color: '#475569', mb: 1 }}>Bounded sample · {activeSqlArtifact.previewRowCount} rows</AiaText>
        {preview.columns.length && preview.parsed.every(Boolean) ? <AiaBox sx={{ border: '1px solid #e2e8f0', borderRadius: 1.5 }}>
          <AiaBox component="table" sx={{ borderCollapse: 'separate', borderSpacing: 0, minWidth: '100%', width: 'max-content', fontSize: 12, fontVariantNumeric: 'tabular-nums' }}>
            <AiaBox component="thead"><AiaBox component="tr">{preview.columns.map((column) => <AiaBox component="th" key={column} scope="col" sx={{ position: 'sticky', top: 0, zIndex: 1, p: 1, textAlign: 'left', color: '#334155', backgroundColor: '#f1f5f9', borderBottom: '1px solid #cbd5e1', whiteSpace: 'nowrap' }}>{column}</AiaBox>)}</AiaBox></AiaBox>
            <AiaBox component="tbody">{preview.parsed.map((row, index) => <AiaBox component="tr" key={index} sx={{ backgroundColor: index % 2 ? '#f8fafc' : '#fff', '&:hover': { backgroundColor: '#eff6ff' } }}>{preview.columns.map((column) => <AiaBox component="td" key={column} sx={{ p: 1, color: row?.[column] == null ? '#94a3b8' : '#334155', borderBottom: '1px solid #e2e8f0', whiteSpace: wordWrap ? 'normal' : 'nowrap', overflowWrap: wordWrap ? 'anywhere' : 'normal', maxWidth: wordWrap ? 280 : undefined }}>{row?.[column] == null ? '—' : String(row[column])}</AiaBox>)}</AiaBox>)}</AiaBox>
          </AiaBox>
        </AiaBox> : <AiaBox component="pre" sx={{ m: 0, p: 1.5, borderRadius: 1.5, backgroundColor: '#f8fafc', color: '#334155', fontSize: 11, whiteSpace: wordWrap ? 'pre-wrap' : 'pre', overflowWrap: wordWrap ? 'anywhere' : 'normal' }}>{activeSqlArtifact.previewRows.join('\n')}</AiaBox>}
      </AiaBox> : null}
      </AiaBox>
    </AiaBox>
  );
}
