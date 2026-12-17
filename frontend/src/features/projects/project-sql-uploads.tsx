"use client";
/* eslint-disable react-hooks/set-state-in-effect -- Upload list state follows the remote request lifecycle. */
import { useEffect, useRef, useState } from 'react';
import CircularProgress from '@mui/material/CircularProgress';
import {
  AiaBox,
  AiaButton,
  AiaTableBody,
  AiaTableCellPrimitive,
  AiaTableContainer,
  AiaTableHead,
  AiaTablePrimitive,
  AiaTableRowPrimitive,
} from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';
import { TerminalRoundedIcon } from '@/utils/icons';
import { TYPOGRAPHY_TOKENS } from '@/config/typography-tokens';
import NewMappingDialog from '@/features/dashboard/NewMappingDialog';
import {
  MAPPINGS_BORDER_RADIUS,
  mappingsBodyEmphasisSx,
  mappingsMutedTextSx,
} from '@/features/mappings/mappings-ui-styles';
import { loadProjectSqlUploads, type SavedSqlUpload } from './project-open-data';

function formatUploadedAt(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return `${date.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })} · ${date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })}`;
}

const tableSx = {
  '& .MuiTableCell-root': {
    borderBottom: '1px solid #edf2f7',
    py: 1.25,
    px: 1.5,
    fontSize: TYPOGRAPHY_TOKENS.secondaryText.fontSize,
    color: TYPOGRAPHY_TOKENS.body.color,
  },
  '& .MuiTableHead-root .MuiTableCell-root': {
    borderBottom: '1px solid #e5e7eb',
    color: TYPOGRAPHY_TOKENS.secondaryText.color,
    textTransform: 'uppercase',
    letterSpacing: '0.04em',
    fontWeight: 600,
    backgroundColor: '#fafafa',
    whiteSpace: 'nowrap',
  },
  '& .MuiTableBody-root .MuiTableRow-root:last-of-type .MuiTableCell-root': { borderBottom: 0 },
} as const;

type ProjectSqlUploadsProps = {
  projectId: string;
  projectName: string;
  /** Uploads already loaded on this visit; shown without asking the server again. */
  preloaded?: SavedSqlUpload[];
  /** Called with the uploads each time they load, so they can be kept for this visit. */
  onLoaded?: (uploads: SavedSqlUpload[]) => void;
};

/**
 * SQL files uploaded to this project. The list comes from the same saved-uploads
 * endpoint as the "Existing Files" picker, so it shows the signed-in user's uploads.
 */
export default function ProjectSqlUploads({ projectId, projectName, preloaded, onLoaded }: ProjectSqlUploadsProps) {
  const [uploads, setUploads] = useState<SavedSqlUpload[]>(() => preloaded ?? []);
  const [status, setStatus] = useState<'loading' | 'ready' | 'unavailable'>(() => (preloaded ? 'ready' : 'loading'));
  // Only Retry or a new upload loads again once the list is here.
  const [hasPreloaded] = useState(() => Boolean(preloaded));
  const onLoadedRef = useRef(onLoaded);
  useEffect(() => {
    onLoadedRef.current = onLoaded;
  }, [onLoaded]);
  const [reloadToken, setReloadToken] = useState(0);
  const [isUploadOpen, setIsUploadOpen] = useState(false);

  useEffect(() => {
    if (hasPreloaded && reloadToken === 0) return;
    const controller = new AbortController();
    setStatus('loading');
    loadProjectSqlUploads(projectId, controller.signal)
      .then((latest) => {
        if (controller.signal.aborted) return;
        setUploads(latest);
        setStatus('ready');
        onLoadedRef.current?.(latest);
      })
      .catch(() => {
        if (!controller.signal.aborted) setStatus('unavailable');
      });
    return () => controller.abort();
  }, [hasPreloaded, projectId, reloadToken]);

  return (
    <AiaBox sx={{ py: 2 }}>
      <AiaBox sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 2, mb: 2 }}>
        <AiaText sx={mappingsMutedTextSx}>
          SQL files you uploaded to this project. Upload a file to create a new mapping from it.
        </AiaText>
        <AiaButton
          variant="contained"
          color="primary"
          size="medium"
          startIcon={<TerminalRoundedIcon sx={{ fontSize: 18 }} />}
          onClick={() => setIsUploadOpen(true)}
          sx={{ flexShrink: 0 }}
        >
          Upload SQL
        </AiaButton>
      </AiaBox>

      <AiaBox
        data-testid="project-sql-uploads"
        sx={{ border: '1px solid #E5E7EB', borderRadius: MAPPINGS_BORDER_RADIUS, bgcolor: '#FFFFFF', overflow: 'hidden' }}
      >
        {status === 'loading' ? (
          <AiaBox role="status" sx={{ minHeight: 160, display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 1.25 }}>
            <CircularProgress size={20} thickness={4.5} />
            <AiaText sx={{ color: '#64748B', fontSize: 13, fontWeight: 600 }}>Loading SQL uploads…</AiaText>
          </AiaBox>
        ) : status === 'unavailable' ? (
          <AiaBox sx={{ py: 5, textAlign: 'center' }}>
            <AiaText sx={{ color: '#DC2626', fontSize: 13, fontWeight: 600 }}>SQL uploads could not be loaded.</AiaText>
            <AiaButton size="small" variant="outlined" sx={{ mt: 1.5 }} onClick={() => setReloadToken((value) => value + 1)}>
              Retry
            </AiaButton>
          </AiaBox>
        ) : uploads.length === 0 ? (
          <AiaBox sx={{ py: 6, textAlign: 'center' }}>
            <AiaText sx={{ color: '#6B7280', fontSize: 14, fontWeight: 600 }}>No SQL uploads yet.</AiaText>
            <AiaText sx={{ color: '#9CA3AF', fontSize: 13, mt: 0.75 }}>
              Uploaded SQL files for {projectName || 'this project'} will appear here.
            </AiaText>
          </AiaBox>
        ) : (
          <AiaTableContainer sx={tableSx}>
            <AiaTablePrimitive size="small">
              <AiaTableHead>
                <AiaTableRowPrimitive>
                  <AiaTableCellPrimitive>FILE NAME</AiaTableCellPrimitive>
                  <AiaTableCellPrimitive sx={{ width: 220 }}>UPLOADED ON</AiaTableCellPrimitive>
                </AiaTableRowPrimitive>
              </AiaTableHead>
              <AiaTableBody>
                {uploads.map((upload) => (
                  <AiaTableRowPrimitive key={upload.request_id} hover>
                    <AiaTableCellPrimitive>
                      <AiaBox sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                        <TerminalRoundedIcon sx={{ fontSize: 16, color: '#64748B' }} />
                        <AiaText sx={mappingsBodyEmphasisSx}>{upload.filename}</AiaText>
                      </AiaBox>
                    </AiaTableCellPrimitive>
                    <AiaTableCellPrimitive sx={{ whiteSpace: 'nowrap' }}>{formatUploadedAt(upload.created_at)}</AiaTableCellPrimitive>
                  </AiaTableRowPrimitive>
                ))}
              </AiaTableBody>
            </AiaTablePrimitive>
          </AiaTableContainer>
        )}
      </AiaBox>

      {isUploadOpen ? (
        <NewMappingDialog
          open
          onClose={() => {
            setIsUploadOpen(false);
            setReloadToken((value) => value + 1);
          }}
          projectId={projectId}
          projectOptions={[{ value: projectId, label: projectName }]}
          initialMode="sql"
        />
      ) : null}
    </AiaBox>
  );
}
