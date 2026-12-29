"use client";

import type { ReactNode } from "react";
import { usePathname } from "next/navigation";
import AppShellGate from "@/features/layout/app-shell-gate";
import SessionGate from "@/features/layout/session-gate";
import WorkspaceProviders from "./workspace-providers";

const HEADER_HIDDEN_PATHS = new Set(["/home", "/landing"]);

export default function WorkspaceShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const normalizedPath = (pathname || "/").replace(/\/+$/, "") || "/";
  const showHeader = !HEADER_HIDDEN_PATHS.has(normalizedPath);

  // The app shell places the header: beside the full-height sidebar, or across the top
  // on screens without the sidebar.
  const shell = (
    <div className="flex h-screen flex-col overflow-hidden">
      <AppShellGate showHeader={showHeader}>
        {showHeader ? <SessionGate>{children}</SessionGate> : children}
      </AppShellGate>
    </div>
  );

  return (
    <WorkspaceProviders>
      {/* Render navigation immediately. Identity bootstrap only coordinates
          scoped page reads; it must not replace the app with a session screen. */}
      {shell}
    </WorkspaceProviders>
  );
}
