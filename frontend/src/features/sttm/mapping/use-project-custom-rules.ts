'use client';

import { useCallback, useEffect, useState } from 'react';

import { listProjectCustomRules, type ProjectCustomRuleRecord } from '@/services/projectService';

export function useProjectCustomRules(projectId: string | null | undefined) {
  const [rules, setRules] = useState<ProjectCustomRuleRecord[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const reload = useCallback(() => setReloadToken((value) => value + 1), []);

  useEffect(() => {
    const normalizedProjectId = projectId?.trim();
    if (!normalizedProjectId) {
      setRules([]);
      setIsLoading(false);
      setError(null);
      return;
    }

    let cancelled = false;
    setIsLoading(true);
    setError(null);
    void listProjectCustomRules(normalizedProjectId)
      .then((records) => {
        if (!cancelled) setRules(records);
      })
      .catch(() => {
        if (!cancelled) {
          setRules([]);
          setError('Saved rules could not be loaded.');
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [projectId, reloadToken]);

  return { rules, isLoading, error, reload };
}
