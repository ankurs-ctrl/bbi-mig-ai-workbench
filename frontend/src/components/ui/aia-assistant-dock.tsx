'use client';

import { createContext, useContext } from 'react';

export type AiaAssistantDockState = {
  open: boolean;
  dockWidth: number;
};

const CLOSED_DOCK: AiaAssistantDockState = { open: false, dockWidth: 0 };

export const AiaAssistantDockContext = createContext<AiaAssistantDockState>(CLOSED_DOCK);

export function useAiaAssistantDock(): AiaAssistantDockState {
  return useContext(AiaAssistantDockContext);
}
