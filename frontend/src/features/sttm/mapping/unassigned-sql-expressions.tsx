'use client';

import { useState } from 'react';
import { AiaBox, AiaButton, AiaDialog, AiaDialogActions, AiaDialogContent, AiaDialogTitle } from '@/components/ui';
import { useSttmBuilderContext } from '@/features/sttm/context/sttm-builder-context';
import { autosaveSttm, previewSqlImportRecovery, type SqlImportRecoveryPreview } from '@/services/projectService';
import { AiaInput } from '@/components/ui/aia-input';
import { AiaText } from '@/components/ui/aia-text';
import { useAppDispatch, useAppSelector } from '@/store/hooks';
import { hasMappingDefinition } from '@/features/sttm/shared/row-validation-state';
import {
  assignUnassignedSqlExpression, editUnassignedSqlExpression, omitUnassignedSqlExpression, openSttmFromBackend,
} from '@/features/sttm/store/sttm-builder-slice';
import type { MappingState } from '@/features/sttm/types/sttm.types';

function ImportedExpression({ row, targets }: { row: MappingState; targets: MappingState[] }) {
  const dispatch = useAppDispatch();
  const [targetId, setTargetId] = useState('');
  const alias = row.importedProjectionSqlName || row.targetSqlName || row.targetColumn;
  const expression = row.expression ?? (row.mappingMode === 'source'
    ? row.sourceColumn ?? row.rule ?? ''
    : row.constantValue ?? '');

  return (
    <AiaBox sx={{ py: 1, display: 'flex', flexDirection: 'column', gap: .75, borderTop: '1px solid', borderColor: 'divider' }}>
      <AiaText sx={{ fontSize: '.8rem', fontWeight: 600 }}>{alias}</AiaText>
      <AiaInput
        value={expression}
        inputProps={{ 'aria-label': `SQL expression for ${alias}` }}
        multiline
        size="small"
        maxRows={4}
        onChange={(expression) => dispatch(editUnassignedSqlExpression({ id: row.id, expression }))}
        sx={{ '& textarea': { fontFamily: 'monospace', fontSize: '.8rem' } }}
      />
      <AiaBox sx={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 1 }}>
        <AiaBox
          component="select"
          aria-label={`Target column for ${alias}`}
          value={targets.some(target => target.id === targetId) ? targetId : ''}
          onChange={(event: React.ChangeEvent<HTMLSelectElement>) => setTargetId(event.target.value)}
          sx={{ maxWidth: '100%', px: 1, py: .5, border: '1px solid', borderColor: 'divider', borderRadius: 1,
            color: 'text.primary', bgcolor: 'background.paper', font: 'inherit', fontSize: '.8rem' }}
        >
          <option value="">{targets.length ? 'Choose an unmapped target' : 'No unmapped targets available'}</option>
          {targets.map(target => <option key={target.id} value={target.id}>{target.targetColumn}</option>)}
        </AiaBox>
        <AiaButton size="small" variant="outlined"
          disabled={!hasMappingDefinition(row) || !targets.some(target => target.id === targetId)}
          onClick={() => dispatch(assignUnassignedSqlExpression({ id: row.id, targetId }))}>
          Assign
        </AiaButton>
        <AiaButton size="small" onClick={() => dispatch(omitUnassignedSqlExpression(row.id))}>Omit</AiaButton>
      </AiaBox>
    </AiaBox>
  );
}

export function UnassignedSqlExpressions() {
  const { unassignedSqlExpressions, mappings, targetAttributeGroup, targets } = useAppSelector(state => state.sttmBuilder);
  if (!unassignedSqlExpressions.length) return null;
  const target = targets.find(table => table.isSelected);
  const catalog = new Set(target?.qualifiedName === targetAttributeGroup?.qualifiedName
    ? targetAttributeGroup?.columns.map(column => column.name) : []);
  const available = mappings.filter(row => catalog.has(row.targetColumn) && !hasMappingDefinition(row));

  return (
    <AiaBox component="details" sx={{ mx: 1, my: .5, flexShrink: 0, border: '1px solid', borderColor: 'divider', borderRadius: 1 }}>
      <AiaBox component="summary" sx={{ px: 1.5, py: 1, cursor: 'pointer', color: 'text.primary', fontSize: '.85rem', fontWeight: 600 }}>
        Unassigned SQL expressions ({unassignedSqlExpressions.length})
      </AiaBox>
      <AiaBox sx={{ maxHeight: 240, overflowY: 'auto', px: 1.5 }}>
        <AiaText sx={{ pb: 1, fontSize: '.8rem', color: 'text.secondary' }}>
          Review these imported expressions and assign them to an unmapped target or omit them.
        </AiaText>
        {unassignedSqlExpressions.map(row => <ImportedExpression key={row.id} row={row} targets={available} />)}
      </AiaBox>
    </AiaBox>
  );
}

export function SqlImportRecovery() {
  const { activeSttmId, flushWorkspace, mappingLoading } = useSttmBuilderContext();
  const dispatch = useAppDispatch();
  const editing = useAppSelector(state => Object.keys(state.sttmBuilder.pendingManualEditSnapshots).length > 0);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<SqlImportRecoveryPreview | null>(null);
  const [message, setMessage] = useState('');

  const loadPreview = async () => {
    if (!activeSttmId || busy || editing || mappingLoading) return;
    setOpen(true);
    setBusy(true);
    setPreview(null);
    setMessage('');
    try {
      const recovery = await previewSqlImportRecovery(activeSttmId);
      setPreview(recovery);
      if (!recovery) setMessage('No missing expressions were found in the saved upload for this mapping.');
    } catch {
      setMessage('Could not read the saved upload. Close this dialog and try again.');
    } finally {
      setBusy(false);
    }
  };

  const restore = async () => {
    if (!preview || !activeSttmId || busy || editing || mappingLoading) return;
    setBusy(true);
    setMessage('');
    try {
      await flushWorkspace();
      await autosaveSttm(activeSttmId, {
        workspace_snapshot: {},
        sql_import_recovery: {
          current_snapshot_id: preview.current_snapshot_id,
          import_snapshot_id: preview.import_snapshot_id,
        },
      });
    } catch {
      setPreview(null);
      setMessage('The recovery could not be confirmed. Reopen the recovery preview to check the latest draft.');
      setBusy(false);
      return;
    }
    try {
      await dispatch(openSttmFromBackend({ sttmId: activeSttmId })).unwrap();
      setOpen(false);
    } catch {
      setPreview(null);
      setMessage('Expressions were restored. Reopen the mapping to review them.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <AiaBox sx={{ display: 'flex', justifyContent: 'flex-end', px: 1, flexShrink: 0 }}>
        <AiaButton size="small" disabled={busy || editing || mappingLoading} onClick={() => void loadPreview()}>
          Recover SQL expressions
        </AiaButton>
      </AiaBox>
      <AiaDialog open={open} fullWidth maxWidth="sm" onClose={() => { if (!busy) setOpen(false); }}>
        <AiaDialogTitle>Recover SQL expressions</AiaDialogTitle>
        <AiaDialogContent>
          {busy && <AiaText role="status">{preview ? 'Restoring expressions…' : 'Checking the saved upload…'}</AiaText>}
          {message && <AiaText role="status">{message}</AiaText>}
          {preview && (
            <>
              <AiaText>Restore {preview.aliases.length} missing expressions to Unassigned SQL expressions for review. Current mappings stay in place.</AiaText>
              <AiaBox component="ul" sx={{ maxHeight: 240, overflowY: 'auto', pl: 3, fontSize: '.85rem' }}>
                {preview.aliases.map((alias, index) => <li key={`${index}:${alias}`}>{alias}</li>)}
              </AiaBox>
            </>
          )}
        </AiaDialogContent>
        <AiaDialogActions>
          <AiaButton variant="outlined" disabled={busy} onClick={() => setOpen(false)}>Close</AiaButton>
          {preview && <AiaButton variant="contained" disabled={busy} onClick={() => void restore()}>Restore expressions</AiaButton>}
        </AiaDialogActions>
      </AiaDialog>
    </>
  );
}
