'use client';

import { useState } from 'react';
import { AiaButton, AiaStack, AiaText } from '@/components/ui';
import type { PendingDeepMessage } from '@/services/migrationAgentService';

export function QueuedDeepMessage({ item, onSteer, onRemove }: {
  item: PendingDeepMessage;
  onSteer?: (id: string) => Promise<void>;
  onRemove?: (id: string) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const act = async (action: (id: string) => Promise<void>) => {
    setBusy(true);
    try { await action(item.id); }
    finally { setBusy(false); }
  };
  const label = item.status === 'saving' ? 'Saving' : item.status === 'submitting' ? 'Submitting'
    : item.status === 'steering' ? 'Applying guidance'
    : item.mode === 'steer' && onSteer ? 'Waiting for a safe step' : 'Queued';

  return (
    <AiaStack direction="row" sx={{ alignItems: 'center', gap: 1, px: 1, py: 0.5,
      '@media (hover: hover) and (pointer: fine)': {
        '& .queued-actions': { opacity: 0 },
        '&:hover .queued-actions, &:focus-within .queued-actions': { opacity: 1 },
      },
    }}>
      <AiaText noWrap title={item.message} sx={{ flex: 1, minWidth: 0, fontSize: 12 }}>
        {label} · {item.message}
      </AiaText>
      {item.status === 'pending' && <AiaStack className="queued-actions" direction="row">
        {onSteer && item.mode !== 'steer' && <AiaButton size="small" disabled={busy}
          onClick={() => void act(onSteer)}>Steer</AiaButton>}
        {onRemove && <AiaButton size="small" disabled={busy}
          onClick={() => void act(onRemove)}>Remove</AiaButton>}
      </AiaStack>}
    </AiaStack>
  );
}
