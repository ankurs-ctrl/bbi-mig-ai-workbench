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
import { SUBTITLE_SX } from "@/config/typography-tokens";
import UserProfileMenu from "./user-profile-menu";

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
        {/* App logo and name, level with the header beside the sidebar and in the
            header's colours, so the two read as one dark band across the top. */}
        <AiaBox
          sx={{
            height: "var(--aia-header-height)",
            minHeight: "var(--aia-header-height)",
            flexShrink: 0,
            display: "flex",
            alignItems: "center",
            justifyContent: displayCollapsed ? "center" : "flex-start",
            px: displayCollapsed ? 0 : 2.5,
            backgroundColor: "var(--aia-header-bgColor)",
            color: "var(--color-header-text)",
            borderBottom: "1px solid var(--aia-border-color)",
            width: "100%",
          }}
        >
          <Link
            href="/dashboard"
            aria-label="AIA Migration Workbench home"
            style={{ display: "flex", alignItems: "center", gap: 12, minWidth: 0, textDecoration: "none", color: "inherit" }}
          >
            <Image
              src={config.branding.logo.dark || config.branding.logo.light}
              alt="STTM Builder Logo"
              width={displayCollapsed ? 34 : 38}
              height={displayCollapsed ? 34 : 38}
              className="object-contain"
              style={{ flexShrink: 0 }}
            />
            {displayCollapsed ? null : (
              <AiaText
                sx={{
                  ...SUBTITLE_SX,
                  color: "var(--color-header-text)",
                  lineHeight: 1.25,
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                }}
              >
                AIA Migration Workbench
              </AiaText>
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
          <AiaBox className="flex flex-col gap-1" sx={{ width: "100%" }}>
            {navItems.map((item) => (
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

        {/* Tour Guide and the signed-in user, right above the collapse button. */}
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
          <UserProfileMenu variant="sidebar" collapsed={displayCollapsed} />
        </AiaBox>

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
