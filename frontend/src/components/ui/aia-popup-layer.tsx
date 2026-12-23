"use client";

import { Portal } from "@mui/material";
import type { ComponentProps } from "react";

import { AiaBox } from "./aia-layout";

/**
 * The layer every pop-up shares: hand-built pop-ups use it, and the theme gives MUI's
 * own pop-ups (dialogs, menus) the same value. Pop-ups on one layer stack in the
 * order they opened, so the pop-up opened last is always on top.
 */
export const AIA_POPUP_Z_INDEX = 1400;

/**
 * The full-screen root of a hand-built pop-up. It is moved to the end of the page
 * when it opens (as MUI moves its dialogs), so it can never end up under an older
 * pop-up, or above a newer one such as an error message.
 */
export function AiaPopupLayer(props: ComponentProps<typeof AiaBox>) {
  return (
    <Portal>
      <AiaBox {...props} />
    </Portal>
  );
}
