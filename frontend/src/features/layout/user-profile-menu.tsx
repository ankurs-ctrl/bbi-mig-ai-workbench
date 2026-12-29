"use client";
/* eslint-disable react-hooks/set-state-in-effect -- The stored name is read once on mount, before the session answers. */
import { AiaAvatar, AiaBox, AiaMenu, AiaMenuItem, AiaSwitch, AiaTooltip } from "@/components/ui";
import { AiaText } from "@/components/ui/aia-text";
import { useEffect, useState } from "react";
import {
  KeyboardArrowDownRoundedIcon,
  LogoutRoundedIcon,
  SettingsOutlinedIcon,
} from "@/utils/icons";
import { authService, getStoredDisplayName } from "@/services/authService";
import type { UserSession } from "@/types/user";
import { useAppDispatch, useAppSelector } from "@/store/hooks";
import { updateAssistantPreferences as updateAssistantPreferencesThunk } from "@/features/sttm/store/sttm-builder-slice";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";

type UserProfileMenuProps = {
  /** "sidebar": dark text at the bottom of the sidebar; "header": light text in the dark header. */
  variant: "sidebar" | "header";
  /** Sidebar collapsed: only the avatar shows, with the name in a tooltip. */
  collapsed?: boolean;
  /** Shown when the session has no role. */
  role?: string;
};

/** The signed-in user's avatar, name and role, with Assistant Settings and Logout. */
export default function UserProfileMenu({ variant, collapsed = false, role = "Publisher" }: UserProfileMenuProps) {
  const dispatch = useAppDispatch();
  const assistantPreferences = useAppSelector((state) => state.sttmBuilder.assistantPreferences);
  const [session, setSession] = useState<UserSession | null>(null);
  const [storedDisplayName, setStoredDisplayName] = useState<string | null>(null);
  const [menuAnchorEl, setMenuAnchorEl] = useState<HTMLElement | null>(null);
  const [settingsAnchorEl, setSettingsAnchorEl] = useState<HTMLElement | null>(null);

  useEffect(() => {
    setStoredDisplayName(getStoredDisplayName());
    let cancelled = false;
    authService
      .getSession()
      .then((response) => {
        if (!cancelled) {
          setSession(response);
          setStoredDisplayName(getStoredDisplayName());
        }
      })
      .catch(() => {
        if (!cancelled) {
          setSession(null);
          // Keep any previously stored display name until logout clears it.
          setStoredDisplayName(getStoredDisplayName());
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const resolvedUserName = session?.display_name?.trim() || storedDisplayName || session?.email || "";
  if (!resolvedUserName) return null;
  const resolvedRole = session?.app_persona
    ? `${session.app_persona.charAt(0)}${session.app_persona.slice(1).toLowerCase()}`
    : role;
  const initials = resolvedUserName
    .split(" ")
    .map((item) => item[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();

  const inSidebar = variant === "sidebar";
  // In the sidebar the menus open to the right of the profile, upwards; in the header, below it.
  const menuPosition = inSidebar
    ? {
        anchorOrigin: { vertical: "bottom", horizontal: "right" },
        transformOrigin: { vertical: "bottom", horizontal: "left" },
      } as const
    : {
        anchorOrigin: { vertical: "bottom", horizontal: "right" },
        transformOrigin: { vertical: "top", horizontal: "right" },
      } as const;

  const handleOpenAssistantSettings = () => {
    const anchor = menuAnchorEl;
    setMenuAnchorEl(null);
    setSettingsAnchorEl(anchor);
  };

  const handleLogout = () => {
    setMenuAnchorEl(null);
    setSettingsAnchorEl(null);
    authService.logout();
  };

  const avatar = (
    <AiaAvatar
      sx={{
        width: inSidebar ? 32 : 28,
        height: inSidebar ? 32 : 28,
        bgcolor: inSidebar ? "#0F172A" : "var(--aia-avatar-bg)",
        color: inSidebar ? "#FFFFFF" : "var(--aia-avatar-textColor)",
        fontSize: 12,
        fontWeight: 700,
        flexShrink: 0,
      }}
    >
      {initials}
    </AiaAvatar>
  );

  const trigger = (
    <AiaBox
      role="button"
      tabIndex={0}
      aria-label={`${resolvedUserName}, ${resolvedRole}. Open profile menu`}
      onClick={(event) => setMenuAnchorEl(event.currentTarget)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          setMenuAnchorEl(event.currentTarget);
        }
      }}
      data-tour={TOUR_TARGETS.userProfile}
      sx={{
        display: "flex",
        alignItems: "center",
        justifyContent: collapsed ? "center" : "flex-start",
        gap: 1.25,
        cursor: "pointer",
        minWidth: 0,
        width: inSidebar ? "100%" : "auto",
        ...(inSidebar
          ? {
              px: collapsed ? 0 : 1,
              py: 0.75,
              borderRadius: "10px",
              color: "var(--aia-sidebar-nav-text-color)",
              "&:hover": { backgroundColor: "#F9FAFB" },
            }
          : {}),
      }}
    >
      {avatar}
      {collapsed ? null : (
        <>
          <AiaBox className="leading-tight" sx={{ minWidth: 0, flex: inSidebar ? 1 : "initial" }}>
            <AiaText
              className="text-[12px] font-semibold"
              sx={{
                fontFamily: "var(--font-body)",
                ...(inSidebar
                  ? { color: "#0F172A", fontSize: 14, fontWeight: 600, lineHeight: 1.3, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }
                  : {}),
              }}
            >
              {resolvedUserName}
            </AiaText>
            <AiaText
              className="text-[11px]/70"
              sx={{ fontFamily: "var(--font-body)", ...(inSidebar ? { color: "#64748B", fontSize: 12, lineHeight: 1.3 } : {}) }}
            >
              {resolvedRole}
            </AiaText>
          </AiaBox>
          <KeyboardArrowDownRoundedIcon
            sx={{
              fontSize: 18,
              color: inSidebar ? "#64748B" : "currentColor",
              transform: inSidebar ? "rotate(-90deg)" : "none",
            }}
          />
        </>
      )}
    </AiaBox>
  );

  return (
    <>
      {collapsed ? (
        <AiaTooltip title={`${resolvedUserName} · ${resolvedRole}`} placement="right" arrow>
          {trigger}
        </AiaTooltip>
      ) : (
        trigger
      )}

      <AiaMenu
        anchorEl={settingsAnchorEl}
        open={Boolean(settingsAnchorEl)}
        onClose={() => setSettingsAnchorEl(null)}
        {...menuPosition}
      >
        <AiaBox sx={{ px: 2, pt: 1.5, pb: 1, minWidth: 320 }}>
          <AiaText sx={{ fontSize: 13, fontWeight: 800, color: "#0f172a" }}>AI assistant settings</AiaText>
          <AiaText sx={{ fontSize: 12, color: "#64748b", mt: 0.35 }}>
            Control whether live business feedback and recommendations appear while you work.
          </AiaText>
        </AiaBox>
        <AiaMenuItem disableRipple sx={{ minWidth: 320, alignItems: "stretch", py: 1.25 }}>
          <AiaBox sx={{ display: "flex", width: "100%", alignItems: "center", gap: 2 }}>
            <AiaBox sx={{ flex: 1, minWidth: 0 }}>
              <AiaText sx={{ fontSize: 13, fontWeight: 700 }}>Live feedback</AiaText>
              <AiaText sx={{ fontSize: 12, color: "#64748b", lineHeight: 1.45 }}>
                Ask business questions from table, join, and derived-source activity.
              </AiaText>
            </AiaBox>
            <AiaBox sx={{ display: "flex", alignItems: "center", minHeight: 40 }}>
              <AiaSwitch
                checked={assistantPreferences.feedback_enabled}
                onChange={(event) =>
                  dispatch(
                    updateAssistantPreferencesThunk({
                      ...assistantPreferences,
                      feedback_enabled: event.target.checked,
                    }),
                  )
                }
              />
            </AiaBox>
          </AiaBox>
        </AiaMenuItem>
        <AiaMenuItem disableRipple sx={{ minWidth: 320, alignItems: "stretch", py: 1.25 }}>
          <AiaBox sx={{ display: "flex", width: "100%", alignItems: "center", gap: 2 }}>
            <AiaBox sx={{ flex: 1, minWidth: 0 }}>
              <AiaText sx={{ fontSize: 13, fontWeight: 700 }}>Live recommendations</AiaText>
              <AiaText sx={{ fontSize: 12, color: "#64748b", lineHeight: 1.45 }}>
                Show proactive join, semantic, and mapping suggestions above the assistant.
              </AiaText>
            </AiaBox>
            <AiaBox sx={{ display: "flex", alignItems: "center", minHeight: 40 }}>
              <AiaSwitch
                checked={assistantPreferences.recommendations_enabled}
                onChange={(event) =>
                  dispatch(
                    updateAssistantPreferencesThunk({
                      ...assistantPreferences,
                      recommendations_enabled: event.target.checked,
                    }),
                  )
                }
              />
            </AiaBox>
          </AiaBox>
        </AiaMenuItem>
      </AiaMenu>

      <AiaMenu
        anchorEl={menuAnchorEl}
        open={Boolean(menuAnchorEl)}
        onClose={() => setMenuAnchorEl(null)}
        {...menuPosition}
      >
        <AiaMenuItem onClick={handleOpenAssistantSettings}>
          <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1.25 }}>
            <SettingsOutlinedIcon sx={{ fontSize: 18, color: "#64748b" }} />
            <AiaText sx={{ fontSize: 13, fontWeight: 600 }}>Assistant Settings</AiaText>
          </AiaBox>
        </AiaMenuItem>
        <AiaMenuItem onClick={handleLogout}>
          <AiaBox sx={{ display: "flex", alignItems: "center", gap: 1.25 }}>
            <LogoutRoundedIcon sx={{ fontSize: 18, color: "#64748b" }} />
            <AiaText sx={{ fontSize: 13, fontWeight: 600 }}>Logout</AiaText>
          </AiaBox>
        </AiaMenuItem>
      </AiaMenu>
    </>
  );
}
