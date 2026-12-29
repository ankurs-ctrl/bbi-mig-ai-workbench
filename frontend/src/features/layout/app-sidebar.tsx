"use client";
import { AiaBox, AiaButton, AiaIconButton, AiaTooltip } from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';

import { useState } from "react";
import Image from "next/image";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  AccountTreeRoundedIcon,
  AdminPanelSettingsRoundedIcon,
  AutoAwesomeRoundedIcon,
  DashboardRoundedIcon,
  FolderRoundedIcon,
  HelpOutlineOutlinedIcon,
  KeyboardDoubleArrowLeftRoundedIcon,
  KeyboardDoubleArrowRightRoundedIcon,
  QuizRoundedIcon,
} from "@/utils/icons";
import NewMappingDialog from "@/features/dashboard/NewMappingDialog";
import type { AppNavItem } from "./app-sidebar-types";
import { APP_NAV_ROUTES, resolveAppNavItem } from "./app-sidebar-types";
import { useAppSidebar } from "./app-sidebar-context";
import { SIDEBAR_NAV_TOKENS } from "@/config/sidebar-nav-tokens";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";
import { useTour } from "@/features/tour/engine";
import { CLIENT_CONFIG as config } from "@/config/client.config";
import UserProfileMenu from "./user-profile-menu";
import { useSignedInStatus } from "./use-signed-in-status";
import RefreshRoundedIcon from "@mui/icons-material/RefreshRounded";
import { refreshAllWorkbenchData } from "@/services/workbenchCacheService";

/** Reload every list and cached copy from the server, then reload the page. */
function refreshAllData() {
  refreshAllWorkbenchData();
  window.location.reload();
}

export const EXPANDED_APP_SIDEBAR_WIDTH = 260;
export const COLLAPSED_APP_SIDEBAR_WIDTH = 70;

const navItems: Array<{
  label: AppNavItem;
  href: string;
  icon: typeof DashboardRoundedIcon;
}> = [
  {
    label: "AI Agent",
    href: APP_NAV_ROUTES["AI Agent"],
    icon: AutoAwesomeRoundedIcon,
  },
  {
    label: "Dashboard",
    href: APP_NAV_ROUTES.Dashboard,
    icon: DashboardRoundedIcon,
  },
  {
    label: "Administration",
    href: APP_NAV_ROUTES.Administration,
    icon: AdminPanelSettingsRoundedIcon,
  },
  {
    label: "Projects",
    href: APP_NAV_ROUTES.Projects,
    icon: FolderRoundedIcon,
  },
  {
    label: "Mappings",
    href: APP_NAV_ROUTES.Mappings,
    icon: AccountTreeRoundedIcon,
  },
  {
    label: "Quiz",
    href: APP_NAV_ROUTES.Quiz,
    icon: QuizRoundedIcon,
  },
];

const SIDEBAR_NAV_TOUR_TARGETS: Partial<Record<AppNavItem, string>> = {
  "AI Agent": TOUR_TARGETS.sidebarAiAgent,
  Dashboard: TOUR_TARGETS.sidebarDashboard,
  Administration: TOUR_TARGETS.sidebarAdministration,
  Projects: TOUR_TARGETS.sidebarProjects,
  Mappings: TOUR_TARGETS.sidebarMappings,
};

type AppSidebarProps = {
  activeNav?: AppNavItem;
  initialNewMappingOpen?: boolean;
};

const sidebarToggleButtonSx = {
  width: 32,
  height: 32,
  p: 0,
  color: "#64748B",
  border: "1px solid #DBE2EA",
  borderRadius: "50%",
  backgroundColor: "#FFFFFF",
  "&:hover": {
    backgroundColor: "#F8FAFC",
  },
} as const;

type SidebarNavItemProps = {
  href: string;
  label: AppNavItem;
  icon: typeof DashboardRoundedIcon;
  isActive: boolean;
  collapsed: boolean;
};

function SidebarNavItem({ href, label, icon: Icon, isActive, collapsed }: SidebarNavItemProps) {
  const linkBody = (
    <AiaBox
      className={`flex w-full items-center rounded-xl ${
        collapsed ? "justify-center px-0" : ""
      }`}
      sx={{
        height: "var(--aia-sidebar-nav-item-height)",
        px: collapsed ? 0 : "var(--aia-sidebar-nav-padding-x)",
        backgroundColor: isActive ? "#F8FAFC" : "transparent",
        "&:hover": {
          backgroundColor: isActive ? "#F8FAFC" : "#F9FAFB",
        },
      }}
    >
      <AiaBox
        className={`flex min-w-0 items-center ${collapsed ? "justify-center" : ""}`}
        sx={{ gap: collapsed ? 0 : "var(--aia-sidebar-nav-icon-gap)" }}
      >
        <Icon
          sx={{
            fontSize: "var(--aia-sidebar-nav-icon-size)",
            color: isActive
              ? "var(--aia-sidebar-nav-active-icon-color)"
              : "var(--aia-sidebar-nav-icon-color)",
          }}
        />
        {!collapsed ? (
          <AiaText
            sx={{
              fontSize: "var(--aia-sidebar-nav-font-size)",
              fontWeight: SIDEBAR_NAV_TOKENS.fontWeight,
              lineHeight: "var(--aia-sidebar-nav-line-height)",
              color: isActive
                ? "var(--aia-sidebar-nav-active-text-color)"
                : "var(--aia-sidebar-nav-text-color)",
            }}
          >
            {label}
          </AiaText>
        ) : null}
      </AiaBox>
    </AiaBox>
  );

  const dataTour = SIDEBAR_NAV_TOUR_TARGETS[label];

  const link = (
    <Link
      href={href}
      data-tour={dataTour}
      aria-current={isActive ? "page" : undefined}
      style={{
        textDecoration: "none",
        color: "inherit",
        display: "flex",
        width: "100%",
      }}
    >
      {linkBody}
    </Link>
  );

  if (!collapsed) {
    return link;
  }

  return (
    <AiaTooltip title={label} placement="right" arrow>
      <AiaBox component="span" sx={{ display: "inline-flex", width: "100%" }}>
        {link}
      </AiaBox>
    </AiaTooltip>
  );
}

export default function AppSidebar({
  activeNav,
  initialNewMappingOpen = false,
}: AppSidebarProps) {
  const router = useRouter();
  const pathname = usePathname();
  const { collapsed, setCollapsed, hydrated } = useAppSidebar();
  const tour = useTour();
  const signedInStatus = useSignedInStatus();
  const [isNewMappingOpen, setIsNewMappingOpen] = useState(initialNewMappingOpen);

  const currentNav = activeNav ?? resolveAppNavItem(pathname);
  const displayCollapsed = hydrated && collapsed;
  const sidebarWidth = displayCollapsed ? COLLAPSED_APP_SIDEBAR_WIDTH : EXPANDED_APP_SIDEBAR_WIDTH;

  return (
    <>
      <AiaBox
        data-tour={TOUR_TARGETS.sidebar}
        sx={{
          display: "flex",
          width: sidebarWidth,
          minWidth: sidebarWidth,
          flexShrink: 0,
          flexDirection: "column",
          height: "100%",
          minHeight: 0,
          borderRight: "1px solid #E8ECF4",
          backgroundColor: "#FFFFFF",
          transition: hydrated ? "width 160ms ease, min-width 160ms ease" : "none",
          overflow: "hidden",
        }}
      >
        {/* App logo and name on white, centred. Expanded: the logo on top, the name below it,
            so the section grows taller than the old header row. */}
        <AiaBox
          sx={{
            height: displayCollapsed ? "var(--aia-header-height)" : "auto",
            minHeight: "var(--aia-header-height)",
            py: displayCollapsed ? 0 : 1.5,
            flexShrink: 0,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            px: displayCollapsed ? 0 : 2.5,
            backgroundColor: "#FFFFFF",
            color: config.branding.colors.primary,
            borderBottom: "1px solid #EEF2F7",
            width: "100%",
          }}
        >
          <Link
            href="/dashboard"
            aria-label="AIA Migration Workbench home"
            style={{
              display: "flex",
              flexDirection: displayCollapsed ? "row" : "column",
              alignItems: "center",
              gap: 8,
              minWidth: 0,
              textDecoration: "none",
              color: "inherit",
            }}
          >
            <Image
              src={config.branding.logo.dark || config.branding.logo.light}
              alt="STTM Builder Logo"
              width={displayCollapsed ? 34 : 60}
              height={displayCollapsed ? 34 : 60}
              className="object-contain"
              style={{ flexShrink: 0 }}
            />
            {/* The name as a logo: a large, light-weight "AIA" spanning two rows on the left, with
                "MIGRATION" and "WORKBENCH" in small spaced capitals stacked beside it, all in the same soft grey. */}
            {displayCollapsed ? null : (
              <AiaBox
                aria-label="AIA Migration Workbench"
                sx={{
                  display: "grid",
                  gridTemplateColumns: "auto auto",
                  gridTemplateRows: "auto auto",
                  columnGap: 1,
                  alignItems: "center",
                  minWidth: 0,
                }}
              >
                <AiaText
                  aria-hidden
                  sx={{
                    gridRow: "1 / span 2",
                    color: "#64748B",
                    fontSize: "1.9rem",
                    fontWeight: 300,
                    lineHeight: 1,
                    letterSpacing: "0.02em",
                  }}
                >
                  AIA
                </AiaText>
                {["Migration", "Workbench"].map((word) => (
                  <AiaText
                    key={word}
                    aria-hidden
                    sx={{
                      color: "#64748B",
                      fontSize: "0.72rem",
                      fontWeight: 700,
                      letterSpacing: "0.2em",
                      lineHeight: 1.35,
                      textTransform: "uppercase",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {word}
                  </AiaText>
                ))}
              </AiaBox>
            )}
          </Link>
        </AiaBox>

        <AiaBox
          sx={{
            flex: 1,
            minHeight: 0,
            display: "flex",
            flexDirection: "column",
            alignItems: displayCollapsed ? "center" : "stretch",
            px: displayCollapsed ? 0 : 2.5,
            py: displayCollapsed ? 2 : 3,
            overflow: "hidden",
            width: "100%",
          }}
        >
          {/* The screen links show only once the app has confirmed the session. */}
          <AiaBox className="flex flex-col gap-1" sx={{ width: "100%" }}>
            {signedInStatus !== "signed-in" ? null : navItems.map((item) => (
              <SidebarNavItem
                key={item.label}
                href={item.href}
                label={item.label}
                icon={item.icon}
                isActive={currentNav === item.label}
                collapsed={displayCollapsed}
              />
            ))}
          </AiaBox>

        </AiaBox>

        {/* Refresh, Tour Guide and the signed-in user, right above the collapse button.
            Shown only once the app has confirmed the session; a signed-in user without
            permission still gets the profile, so Logout stays reachable. */}
        {signedInStatus === "signed-in" || signedInStatus === "no-access" ? (
        <AiaBox
          sx={{
            px: displayCollapsed ? 0 : 1.5,
            py: 1.25,
            display: "flex",
            flexDirection: "column",
            alignItems: displayCollapsed ? "center" : "stretch",
            gap: 1,
            width: "100%",
            flexShrink: 0,
            borderTop: "1px solid #EEF2F7",
          }}
        >
          {signedInStatus === "signed-in" ? (
          <>
          {displayCollapsed ? (
            <AiaTooltip title="Refresh all Workbench data" placement="right" arrow>
              <AiaIconButton
                aria-label="Refresh all Workbench data"
                onClick={refreshAllData}
                sx={{ ...sidebarToggleButtonSx, width: 36, height: 36, borderRadius: "10px" }}
              >
                <RefreshRoundedIcon sx={{ fontSize: 19 }} />
              </AiaIconButton>
            </AiaTooltip>
          ) : (
            <AiaTooltip title="Reload all projects and mappings from the server" placement="right" arrow>
              <AiaButton
                variant="outlined"
                size="medium"
                aria-label="Refresh all Workbench data"
                startIcon={<RefreshRoundedIcon sx={{ fontSize: 18 }} />}
                onClick={refreshAllData}
                sx={{ textTransform: "none", fontWeight: 600, justifyContent: "center" }}
              >
                Refresh
              </AiaButton>
            </AiaTooltip>
          )}
          {displayCollapsed ? (
            <AiaTooltip title="Tour Guide" placement="right" arrow>
              <AiaIconButton
                aria-label="Start tour guide"
                onClick={() => tour.startTourForPath(pathname)}
                sx={{ ...sidebarToggleButtonSx, width: 36, height: 36, borderRadius: "10px" }}
              >
                <HelpOutlineOutlinedIcon sx={{ fontSize: 19 }} />
              </AiaIconButton>
            </AiaTooltip>
          ) : (
            <AiaButton
              variant="outlined"
              size="medium"
              aria-label="Start tour guide"
              startIcon={<HelpOutlineOutlinedIcon sx={{ fontSize: 18 }} />}
              onClick={() => tour.startTourForPath(pathname)}
              sx={{ textTransform: "none", fontWeight: 600, justifyContent: "center" }}
            >
              Tour Guide
            </AiaButton>
          )}
          {/* A line between Tour Guide and the signed-in user. */}
          <AiaBox
            aria-hidden
            sx={{ alignSelf: "stretch", borderTop: "1px solid #EEF2F7", mx: displayCollapsed ? 1.5 : 0 }}
          />
          </>
          ) : null}
          <UserProfileMenu variant="sidebar" collapsed={displayCollapsed} />
        </AiaBox>
        ) : null}

        <AiaBox
          sx={{
            px: displayCollapsed ? 0 : 1.5,
            py: 1,
            display: "flex",
            justifyContent: displayCollapsed ? "center" : "flex-start",
            width: "100%",
            alignItems: "center",
            flexShrink: 0,
            borderTop: "1px solid #EEF2F7",
            backgroundColor: "#FFFFFF",
          }}
        >
          {displayCollapsed ? (
            <AiaTooltip title="Expand sidebar" placement="right" arrow>
              <AiaIconButton
                aria-label="Expand sidebar"
                onClick={() => setCollapsed(false)}
                sx={sidebarToggleButtonSx}
              >
                <KeyboardDoubleArrowRightRoundedIcon sx={{ fontSize: 18 }} />
              </AiaIconButton>
            </AiaTooltip>
          ) : (
            <AiaIconButton
              aria-label="Collapse sidebar"
              onClick={() => setCollapsed(true)}
              sx={sidebarToggleButtonSx}
            >
              <KeyboardDoubleArrowLeftRoundedIcon sx={{ fontSize: 18 }} />
            </AiaIconButton>
          )}
        </AiaBox>
      </AiaBox>

      <NewMappingDialog
        open={isNewMappingOpen}
        onClose={() => {
          setIsNewMappingOpen(false);
          if (initialNewMappingOpen) {
            router.replace(APP_NAV_ROUTES.Dashboard);
          }
        }}
      />
    </>
  );
}
