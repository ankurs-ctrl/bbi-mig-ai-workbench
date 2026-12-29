"use client";

import { Suspense } from "react";
import { usePathname, useSearchParams } from "next/navigation";
import AppHeader from "./app-header";
import AppShell from "./app-shell";
import {
  resolveAppNavItem,
  shouldShowAppSidebar,
} from "./app-sidebar-types";

type AppShellGateProps = {
  children: React.ReactNode;
  /** False on screens that show no header (e.g. sign-in). */
  showHeader?: boolean;
};

function AppShellGateContent({ children, showHeader = true }: AppShellGateProps) {
  const pathname = usePathname();
  const searchParams = useSearchParams();

  if (!shouldShowAppSidebar(pathname)) {
    return (
      <>
        {showHeader ? <AppHeader /> : null}
        <div className="flex min-h-0 flex-1 flex-col overflow-auto">
          {children}
        </div>
      </>
    );
  }

  const initialNewMappingOpen =
    pathname.startsWith("/dashboard") && searchParams.get("newMapping") === "1";

  return (
    <AppShell
      activeNav={resolveAppNavItem(pathname)}
      initialNewMappingOpen={initialNewMappingOpen}
      header={showHeader ? <AppHeader besideSidebar /> : null}
    >
      {children}
    </AppShell>
  );
}

export default function AppShellGate({ children, showHeader = true }: AppShellGateProps) {
  return (
    <Suspense fallback={children}>
      <AppShellGateContent showHeader={showHeader}>{children}</AppShellGateContent>
    </Suspense>
  );
}
