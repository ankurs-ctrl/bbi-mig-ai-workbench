'use client';

import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  type DialogProps,
} from '@mui/material';
import { useAiaAssistantDock } from './aia-assistant-dock';

/**
 * App-wide rule: a pop-up never closes from a click on its backdrop. It closes
 * only from its own close/cancel controls (Escape still works for keyboard users).
 */
export function AiaDialog({ disableEnforceFocus, sx, onClose, ...props }: DialogProps) {
  const dock = useAiaAssistantDock();
  const dockSx = dock.dockWidth
    ? { right: `${dock.dockWidth}px`, transition: 'right 220ms ease' }
    : null;
  return (
    <Dialog
      {...props}
      onClose={(event, reason) => {
        if (reason === 'backdropClick') return;
        onClose?.(event, reason);
      }}
      disableEnforceFocus={disableEnforceFocus ?? dock.open}
      sx={[dockSx, ...(Array.isArray(sx) ? sx : [sx])]}
    />
  );
}

export const AiaDialogTitle = DialogTitle;
export const AiaDialogContent = DialogContent;
export const AiaDialogActions = DialogActions;
