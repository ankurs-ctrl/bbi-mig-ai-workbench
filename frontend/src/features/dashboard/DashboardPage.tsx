"use client";
import { AiaBox, AiaLoadingOverlay } from '@/components/ui';
import { MODAL_ABOVE_AI_CHAT_Z_INDEX } from "@/features/ai-agent/ai-chat-layout-constants";

import { useEffect, useState } from "react";
import DashboardStats from "./DashboardStats";
import QuickStatsPanel from "./QuickStatsPanel";
import RecentMappingsPanel from "./RecentMappingsPanel";
import DashboardHeader from "./DashboardHeader";
import {
  getAllProjectsSummary,
  getCachedProjectsSummary,
  subscribeProjectMetadata,
  type ProjectRecord,
  type STTMRecord,
} from "@/services/projectService";

type DashboardPageProps = {
  initialNewMappingOpen?: boolean;
};

export default function DashboardPage(_props: DashboardPageProps) {
  const [initialSummary] = useState(() => getCachedProjectsSummary());
  const [projects, setProjects] = useState<ProjectRecord[]>(initialSummary?.projects ?? []);
  const [sttms, setSttms] = useState<STTMRecord[]>(initialSummary?.sttms ?? []);
  const [isLoading, setIsLoading] = useState(!initialSummary);

  useEffect(() => {
    let cancelled = false;
    setIsLoading(!initialSummary);
    const unsubscribe = subscribeProjectMetadata(() => {
      const summary = getCachedProjectsSummary();
      if (!cancelled && summary) { setProjects(summary.projects); setSttms(summary.sttms); setIsLoading(false); }
    });
    getAllProjectsSummary()
      .then((summary) => {
        if (cancelled) return;
        setProjects(summary.projects);
        setSttms(summary.sttms);
      })
      .catch((error) => {
        if (process.env.NODE_ENV === "development") {
          console.warn("Dashboard project/STTM metadata is unavailable.", error);
        }
        if (!cancelled) {
          setProjects([]);
          setSttms([]);
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true; unsubscribe();
    };
  }, []);

  return (
    <AiaBox
      sx={{
        position: "relative",
        flex: 1,
        minHeight: 0,
        overflowY: "auto",
        px: 3,
        py: 2.5,
      }}
    >
      <DashboardHeader />

      <AiaBox className="mt-6">
        <DashboardStats projects={projects} sttms={sttms} />
      </AiaBox>

      <AiaBox className="mt-8 grid grid-cols-1 gap-6 xl:grid-cols-2">
        <QuickStatsPanel sttms={sttms} />
        <RecentMappingsPanel projects={projects} sttms={sttms} />
      </AiaBox>
      <AiaLoadingOverlay blocking zIndex={MODAL_ABOVE_AI_CHAT_Z_INDEX} open={isLoading} label="Loading dashboard data…" />
    </AiaBox>
  );
}
