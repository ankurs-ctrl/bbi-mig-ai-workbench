'use client';

import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  type DialogProps,
} from '@mui/material';
import { useAiaAssistantDock } from './aia-assistant-dock';

export function AiaDialog({ disableEnforceFocus, sx, ...props }: DialogProps) {
  const dock = useAiaAssistantDock();
  const dockSx = dock.dockWidth
    ? { right: `${dock.dockWidth}px`, transition: 'right 220ms ease' }
    : null;
  return (
    <Dialog
      {...props}
      disableEnforceFocus={disableEnforceFocus ?? dock.open}
      sx={[dockSx, ...(Array.isArray(sx) ? sx : [sx])]}
    />
  );
}

export const AiaDialogTitle = DialogTitle;
export const AiaDialogContent = DialogContent;
export const AiaDialogActions = DialogActions;
