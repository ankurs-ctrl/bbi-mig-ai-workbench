'use client';

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

import { useAppDispatch } from '@/store/hooks';
import { setValidationValuesSignature } from '../store/sttm-builder-slice';
import { firmValuesSignature } from '../shared/validation-context';
import { listProjectAttributes, readCachedProjectAttributes } from '@/services/projectService';
import { cacheScope, onCacheIdentityChange } from '@/services/session-cache-scope';
import type { ProjectAttributeRecord } from '@/services/projectService';

import {
  filterAttributesForProject,
  normalizeProjectAttributeRecords,
  STTM_PROJECT_ATTRIBUTES_CHANGED_EVENT,
} from './project-attribute-utils';

export function useProjectAttributes(projectId: string | null | undefined) {
  const dispatch = useAppDispatch();
  const [attributes, setAttributes] = useState<ProjectAttributeRecord[]>(
    () => readCachedProjectAttributes(projectId?.trim() ?? '') ?? [],
  );
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const lastSuccessfulRead = useRef(0);
  const [loadedProject, setLoadedProject] = useState<string | null>(
    () => {
      const id = projectId?.trim();
      return id && readCachedProjectAttributes(id) ? id : null;
    },
  );
  const currentProject = useRef(projectId);
  useLayoutEffect(() => { currentProject.current = projectId; }, [projectId]);
  const requestSequence = useRef(0);

  const loadProjectAttributes = useCallback(async (refresh: boolean) => {
    const sequence = ++requestSequence.current;
    const normalizedProjectId = projectId?.trim();
    if (!normalizedProjectId) {
      setAttributes([]);
      setIsLoading(false);
      setLoadedProject(null);
      return;
    }

    const cached = refresh ? undefined : readCachedProjectAttributes(normalizedProjectId);
    setIsLoading(!cached);
    setError(null);
    try {
      const records = cached ?? await listProjectAttributes(normalizedProjectId, undefined, {
        bypassCache: refresh,
        useCached: !refresh,
      });
      if (currentProject.current?.trim() !== normalizedProjectId || sequence !== requestSequence.current) return;
      lastSuccessfulRead.current = Date.now();
      dispatch(setValidationValuesSignature({projectId:normalizedProjectId,signature:firmValuesSignature(records)}));
      setAttributes(
        filterAttributesForProject(
          normalizeProjectAttributeRecords(records, normalizedProjectId),
          normalizedProjectId,
        ),
      );
    } catch {
      if (currentProject.current?.trim() === normalizedProjectId && sequence === requestSequence.current) {
        setError('Project values could not be refreshed. Displayed values may be stale; SQL compilation reloads authoritative values.');
      }
    } finally {
      if (sequence === requestSequence.current && currentProject.current?.trim() === normalizedProjectId) {
        setIsLoading(false);
        setLoadedProject(normalizedProjectId);
      }
    }
  }, [projectId,dispatch]);

  const reloadProjectAttributes = useCallback(() => loadProjectAttributes(true), [loadProjectAttributes]);
  useEffect(() => {
    const normalizedProjectId = projectId?.trim() ?? '';
    const cached = readCachedProjectAttributes(normalizedProjectId);
    setAttributes(cached ?? []);
    setLoadedProject(cached ? normalizedProjectId : null);
    setError(null);
    lastSuccessfulRead.current = 0;
    void loadProjectAttributes(false);
    return onCacheIdentityChange(() => {
      requestSequence.current += 1;
      setAttributes([]);
      setLoadedProject(null);
      lastSuccessfulRead.current = 0;
      queueMicrotask(() => {
        if (cacheScope() && currentProject.current?.trim() === normalizedProjectId) void loadProjectAttributes(false);
      });
    });
  }, [loadProjectAttributes, projectId]);

  useEffect(() => {
    const normalizedProjectId = projectId?.trim();
    if (!normalizedProjectId) {
      return;
    }

    const handleAttributesChanged = (event: Event) => {
      const detail = (event as CustomEvent<{ projectId?: string }>).detail;
      if (!detail?.projectId || detail.projectId === normalizedProjectId) {
        void reloadProjectAttributes();
      }
    };

    const handleWindowFocus = () => {
      if (Date.now() - lastSuccessfulRead.current >= 30_000) void reloadProjectAttributes();
    };

    window.addEventListener(STTM_PROJECT_ATTRIBUTES_CHANGED_EVENT, handleAttributesChanged);
    window.addEventListener('focus', handleWindowFocus);

    return () => {
      window.removeEventListener(STTM_PROJECT_ATTRIBUTES_CHANGED_EVENT, handleAttributesChanged);
      window.removeEventListener('focus', handleWindowFocus);
    };
  }, [projectId, reloadProjectAttributes]);

  const projectAttributes = useMemo(() => filterAttributesForProject(attributes, projectId), [attributes, projectId]);
  return {
    projectAttributes,
    isLoadingProjectAttributes: isLoading || Boolean(projectId?.trim() && loadedProject !== projectId.trim()),
    projectAttributesError: error,
    reloadProjectAttributes,
  };
}
