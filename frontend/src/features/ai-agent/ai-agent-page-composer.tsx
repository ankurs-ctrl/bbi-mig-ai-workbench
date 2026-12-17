"use client";

import { QueuedDeepMessage } from "./queued-deep-message";
import { useRef, useState } from "react";
import { InputBase, ListItemIcon, ListItemText, MenuList } from "@mui/material";
import {
  AiaBox,
  AiaDivider,
  AiaIconButton,
  AiaButton,
  AiaMenu,
  AiaMenuItem,
  AiaStack,
  AiaSelect,
} from "@/components/ui";
import { AiaText } from "@/components/ui/aia-text";
import { AIA_DATA_TABLE_FILTER_SELECT_SX } from "@/components/ui/aia-table/aia-data-table-styles";
import { textStyleCssVars } from "@/config/typography-tokens";
import { AI_AGENT_PAGE_CONTENT_MAX_WIDTH } from "@/features/ai-agent/ai-chat-layout-constants";
import {
  AddRoundedIcon,
  CheckRoundedIcon,
  ChecklistRtlRoundedIcon,
  FileUploadOutlinedIcon,
  KeyboardArrowDownRoundedIcon,
  NorthIcon,
  CloseRoundedIcon,
  SmartToyIcon,
} from "@/utils/icons";

import { useAiAgentSendApi, type AiAgentSendOptions } from "./use-ai-agent-send";
import { ContextMeter } from "./context-meter";

type ChatMode = "plan" | "agent";

type EffortOption = {
  id: string;
  label: string;
  description: string;
};

type ModelOption = {
  id: string;
  label: string;
};

const EFFORT_OPTIONS: EffortOption[] = [
  {
    id: "auto",
    label: "Auto",
    description: "Balances quality and cost. Recommended for most work.",
  },
  {
    id: "high",
    label: "High effort",
    description: "Deeper reasoning for hard tasks. Highest quality, highest cost.",
  },
  {
    id: "medium",
    label: "Medium effort",
    description: "Solid quality for everyday work. Good balance of speed and depth.",
  },
  {
    id: "low",
    label: "Low effort",
    description: "Faster responses at lower cost. Best for simple questions.",
  },
];

type AiAgentPageComposerProps = {
  value: string;
  onChange: (value: string) => void;
  onSend: (options?: AiAgentSendOptions) => void;
  options?: AiAgentSendOptions;
  onOptionsChange?: (options: AiAgentSendOptions) => void;
  disabled?: boolean;
  loading?: boolean;
  /** Centered under empty-state greeting vs docked at bottom of chat. */
  placement?: "docked" | "centered";
  placeholder?: string;
  /** Outer content width. Use full container width in project browse. */
  contentMaxWidth?: number | string;
};

export function AiAgentPageComposer({
  value,
  onChange,
  onSend,
  options,
  onOptionsChange,
  disabled = false,
  loading = false,
  placement = "docked",
  placeholder = "Ask or build anything...",
  contentMaxWidth = AI_AGENT_PAGE_CONTENT_MAX_WIDTH,
}: AiAgentPageComposerProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [plusAnchor, setPlusAnchor] = useState<null | HTMLElement>(null);
  const [modelAnchor, setModelAnchor] = useState<null | HTMLElement>(null);
  const [localOptions, setLocalOptions] = useState<AiAgentSendOptions>({ runMode: "auto", effort: "auto", modelName: null });
  const execution = options ?? localOptions;
  const changeOptions = onOptionsChange ?? setLocalOptions;
  const chatMode: ChatMode = execution.runMode === "plan" ? "plan" : "agent";
  const effortId = execution.effort === "light" ? "low" : execution.effort;
  const modelId = execution.modelName;
  const setChatMode = (mode: ChatMode) => changeOptions({ ...execution, runMode: mode === "plan" ? "plan" : "auto" });
  const setModelId = (modelName: string | null) => changeOptions({ ...execution, modelName });

  const api = useAiAgentSendApi();
  const assistantMode = api.assistantMode ?? "deep";
  const deepMode = assistantMode === "deep";
  const [queueBusy, setQueueBusy] = useState(false);
  const [queueError, setQueueError] = useState<string | null>(null);
  const queueMode = deepMode && Boolean(api.canQueue) && (loading || api.waitingForAnswer);
  const queue = async (mode: 'queue' | 'steer') => {
    if (!api.queueMessage || queueBusy || !value.trim()) return;
    setQueueBusy(true);
    setQueueError(null);
    try {
      await api.queueMessage(value.trim(), mode, execution);
      onChange("");
    } catch (error) {
      setQueueError(error instanceof Error ? error.message : "Could not save the message.");
    } finally {
      setQueueBusy(false);
    }
  };
  const submit = () => queueMode ? void queue('queue') : onSend(execution);
  const modelOptions = (api.modelOptions ?? []).map(id => ({ id, label: id }));
  const canSend = (!loading || queueMode) && !queueBusy && !disabled && (!deepMode || api.deepAvailable !== false) && !api.attachmentUploading && !api.inputBlocked && value.trim().length > 0;
  const selectedEffort = EFFORT_OPTIONS.find((option) => option.id === effortId);
  const selectedModel = modelOptions.find((option) => option.id === modelId);
  const selectionLabel = selectedModel?.label ?? selectedEffort?.label ?? "Auto";

  const closePlusMenu = () => setPlusAnchor(null);
  const closeModelMenu = () => setModelAnchor(null);

  return (
    <AiaBox
      sx={{
        flexShrink: 0,
        px: placement === "centered" ? 0 : { xs: 2, md: 3 },
        pb: placement === "centered" ? 0 : 2.5,
        pt: placement === "centered" ? 0 : 1,
        width: "100%",
      }}
    >
      <AiaBox sx={{ width: "100%", maxWidth: contentMaxWidth, mx: "auto" }}>
        {deepMode && api.pendingMessages?.map(item => (
          <QueuedDeepMessage key={item.id} item={item}
            onSteer={api.isRunning && !api.waitingForAnswer ? api.steerQueuedMessage : undefined}
            onRemove={api.removeQueuedMessage} />
        ))}
        {deepMode && (queueError || api.inboxError) && <AiaText role="alert" sx={{ color: '#b91c1c', fontSize: 12, mb: 0.5 }}>
          {queueError || api.inboxError}
        </AiaText>}
        <AiaBox
          sx={{
            display: "flex",
            flexDirection: "column",
            gap: 1,
            px: 1.75,
            pt: 1.5,
            pb: 1.25,
            borderRadius: "24px",
            border: "1px solid #E2E8F0",
            backgroundColor: "#FFFFFF",
            boxShadow: "0 1px 2px rgba(15, 23, 42, 0.04)",
          }}
        >
          <InputBase
            multiline
            minRows={2}
            maxRows={6}
            value={value}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                if (canSend) submit();
              }
            }}
            placeholder={queueMode ? "Queue a follow-up or steer this run…" : placeholder}
            disabled={disabled || queueBusy || (!deepMode && loading)}
            fullWidth
            sx={{
              ...textStyleCssVars("body"),
              alignItems: "flex-start",
              "& .MuiInputBase-input": {
                padding: "2px 4px",
                fontSize: 15,
                lineHeight: 1.5,
                color: "#0F172A",
              },
              "& .MuiInputBase-input::placeholder": {
                color: "#94A3B8",
                opacity: 1,
              },
            }}
          />

          <AiaStack
            direction="row"
            spacing={1}
            sx={{ alignItems: "center", justifyContent: "space-between" }}
          >
            <AiaIconButton
              size="small"
              aria-label="Add options"
              title="Add options"
              disabled={disabled || loading || !deepMode}
              onClick={(event) => setPlusAnchor(event.currentTarget)}
              sx={{
                width: 34,
                height: 34,
                border: "1px solid #E2E8F0",
                borderRadius: "50%",
                color: "#334155",
                backgroundColor: "#FFFFFF",
                "&:hover": { backgroundColor: "#F8FAFC" },
              }}
            >
              <AddRoundedIcon sx={{ fontSize: 20 }} />
            </AiaIconButton>

            <AiaStack direction="row" spacing={0.75} sx={{ alignItems: "center", flexWrap: "wrap" }}>
              {assistantMode === 'deep' && api.contextUsage ? <ContextMeter usage={api.contextUsage} /> : null}
              <AiaSelect
                value={assistantMode}
                options={api.deepAvailable === true || assistantMode === 'deep'
                  ? [{ label: "Quick Assistant", value: "quick" }, { label: "Deep Agent", value: "deep" }]
                  : [{ label: "Quick Assistant", value: "quick" }]}
                menuItemSx={{ fontSize: 12.5, py: 0.8, "& .MuiListItemText-primary": { fontSize: 12.5, lineHeight: 1.4 } }}
                menuPlacement="above"
                onChange={(next) => api.onAssistantModeChange?.((Array.isArray(next) ? next[0] : next) as "quick" | "deep")}
                disabled={disabled || loading || api.isRunning || !api.onAssistantModeChange}
                fullWidth={false}
                size="small"
                sx={{
                  ...AIA_DATA_TABLE_FILTER_SELECT_SX,
                  width: "auto",
                  minWidth: 136,
                  "& .MuiSelect-select": { ...AIA_DATA_TABLE_FILTER_SELECT_SX["& .MuiSelect-select"], fontSize: 12.5 },
                }}
              />
              {deepMode && <AiaBox
                component="button"
                type="button"
                disabled={disabled || loading}
                onClick={(event) => setModelAnchor(event.currentTarget)}
                sx={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 0.35,
                  border: "none",
                  background: "transparent",
                  cursor: disabled || loading ? "default" : "pointer",
                  color: "#64748B",
                  px: 0.75,
                  py: 0.5,
                  borderRadius: "999px",
                  "&:hover": {
                    backgroundColor: disabled || loading ? "transparent" : "#F8FAFC",
                  },
                }}
              >
                <AiaText sx={{ fontSize: 13, fontWeight: 600, color: "#64748B" }}>
                  {selectionLabel}
                </AiaText>
                <KeyboardArrowDownRoundedIcon sx={{ fontSize: 18, color: "#94A3B8" }} />
              </AiaBox>}

              {api.isRunning && api.cancel && (
                <AiaIconButton aria-label="Stop agent" onClick={api.cancel}>
                  <CloseRoundedIcon sx={{ fontSize: 20 }} />
                </AiaIconButton>
              )}
              <AiaIconButton aria-label="Send message" onClick={submit} disabled={!canSend}
                sx={{
                  width: 36,
                  height: 36,
                  flexShrink: 0,
                  backgroundColor: canSend ? "#BFDBFE" : "#E2E8F0",
                  color: canSend ? "#1D4ED8" : "#94A3B8",
                  "&:hover": {
                    backgroundColor: canSend ? "#93C5FD" : "#E2E8F0",
                  },
                  "&.Mui-disabled": {
                    backgroundColor: "#E2E8F0",
                    color: "#94A3B8",
                  },
                }}
              >
                <NorthIcon sx={{ fontSize: 20 }} />
              </AiaIconButton>
            </AiaStack>
          </AiaStack>
        </AiaBox>

        {api.attachments?.map(file => <AiaText key={file.id} sx={{ fontSize: 12, px: 2 }}>{file.name}</AiaText>)}
        <input
          ref={fileInputRef}
          type="file"
          hidden
          multiple
          onChange={async (event) => {
            if (deepMode) for (const file of Array.from(event.target.files ?? [])) await api.attachFile?.(file);
            if (fileInputRef.current) fileInputRef.current.value = "";
          }}
        />

        <AiaMenu
          anchorEl={plusAnchor}
          open={Boolean(plusAnchor)}
          onClose={closePlusMenu}
          anchorOrigin={{ vertical: "top", horizontal: "left" }}
          transformOrigin={{ vertical: "bottom", horizontal: "left" }}
          slotProps={{
            paper: {
              sx: {
                mt: -0.5,
                minWidth: 280,
                width: 300,
                borderRadius: "12px",
                border: "1px solid #E2E8F0",
                backgroundColor: "#FFFFFF",
                boxShadow: "0 8px 24px rgba(15, 23, 42, 0.12)",
              },
            },
          }}
        >
          <MenuList dense sx={{ py: 0.5 }}>
            <AiaMenuItem
              selected={chatMode === "plan"}
              onClick={() => {
                setChatMode("plan");
                closePlusMenu();
              }}
              sx={{ py: 1.1, px: 1.5 }}
            >
              <ListItemIcon sx={{ minWidth: 34 }}>
                <ChecklistRtlRoundedIcon sx={{ fontSize: 18, color: "#475569" }} />
              </ListItemIcon>
              <ListItemText
                primary="Plan mode"
                slotProps={{
                  primary: { sx: { fontSize: 13, fontWeight: 600, color: "#0F172A" } },
                }}
              />
              {chatMode === "plan" ? (
                <CheckRoundedIcon sx={{ fontSize: 16, color: "#2563EB" }} />
              ) : null}
            </AiaMenuItem>
            <AiaMenuItem
              selected={chatMode === "agent"}
              onClick={() => {
                setChatMode("agent");
                closePlusMenu();
              }}
              sx={{ py: 1.1, px: 1.5 }}
            >
              <ListItemIcon sx={{ minWidth: 34 }}>
                <SmartToyIcon sx={{ fontSize: 18, color: "#475569" }} />
              </ListItemIcon>
              <ListItemText
                primary="Agent mode"
                slotProps={{
                  primary: { sx: { fontSize: 13, fontWeight: 600, color: "#0F172A" } },
                }}
              />
              {chatMode === "agent" ? (
                <CheckRoundedIcon sx={{ fontSize: 16, color: "#2563EB" }} />
              ) : null}
            </AiaMenuItem>
            <AiaDivider sx={{ my: 0.5 }} />
            <AiaMenuItem
              onClick={() => {
                closePlusMenu();
                fileInputRef.current?.click();
              }}
              sx={{ py: 1.1, px: 1.5 }}
            >
              <ListItemIcon sx={{ minWidth: 34 }}>
                <FileUploadOutlinedIcon sx={{ fontSize: 18, color: "#475569" }} />
              </ListItemIcon>
              <ListItemText
                primary="Upload"
                slotProps={{
                  primary: { sx: { fontSize: 13, fontWeight: 600, color: "#0F172A" } },
                }}
              />
            </AiaMenuItem>
          </MenuList>
        </AiaMenu>

        <AiaMenu
          anchorEl={modelAnchor}
          open={Boolean(modelAnchor)}
          onClose={closeModelMenu}
          anchorOrigin={{ vertical: "top", horizontal: "right" }}
          transformOrigin={{ vertical: "bottom", horizontal: "right" }}
          slotProps={{
            paper: {
              sx: {
                mt: -0.5,
                minWidth: 320,
                maxWidth: 360,
                maxHeight: 420,
                borderRadius: "12px",
                border: "1px solid #E2E8F0",
                backgroundColor: "#FFFFFF",
                boxShadow: "0 8px 24px rgba(15, 23, 42, 0.12)",
              },
            },
          }}
        >
          <MenuList dense sx={{ py: 0.75 }}>
            <AiaText
              sx={{
                px: 2,
                pb: 0.75,
                fontSize: 11,
                fontWeight: 700,
                letterSpacing: 0.5,
                color: "#94A3B8",
              }}
            >
              EFFORT
            </AiaText>
            {EFFORT_OPTIONS.map((option) => {
              const selected = modelId == null && effortId === option.id;
              return (
                <AiaMenuItem
                  key={option.id}
                  selected={selected}
                  onClick={() => {
                    changeOptions({ ...execution, effort: option.id === "low" ? "light" : option.id as AiAgentSendOptions["effort"], modelName: null });
                    closeModelMenu();
                  }}
                  sx={{ alignItems: "flex-start", py: 1.1 }}
                >
                  <ListItemText
                    primary={option.label}
                    secondary={option.description}
                    slotProps={{
                      primary: {
                        sx: { fontSize: 13, fontWeight: 650, color: "#0F172A" },
                      },
                      secondary: {
                        sx: {
                          fontSize: 11.5,
                          color: "#94A3B8",
                          lineHeight: 1.4,
                          whiteSpace: "normal",
                        },
                      },
                    }}
                  />
                  {selected ? (
                    <CheckRoundedIcon sx={{ fontSize: 16, color: "#2563EB", mt: 0.35 }} />
                  ) : null}
                </AiaMenuItem>
              );
            })}
            <AiaBox sx={{ height: 8 }} />
            <AiaText
              sx={{
                px: 2,
                pb: 0.75,
                fontSize: 11,
                fontWeight: 700,
                letterSpacing: 0.5,
                color: "#94A3B8",
              }}
            >
              MODELS
            </AiaText>
            {modelOptions.map((option) => {
              const selected = modelId === option.id;
              return (
                <AiaMenuItem
                  key={option.id}
                  selected={selected}
                  onClick={() => {
                    setModelId(option.id);
                    closeModelMenu();
                  }}
                  sx={{ py: 1.1 }}
                >
                  <ListItemText
                    primary={option.label}
                    slotProps={{
                      primary: {
                        sx: { fontSize: 13, fontWeight: 650, color: "#0F172A" },
                      },
                    }}
                  />
                  {selected ? (
                    <CheckRoundedIcon sx={{ fontSize: 16, color: "#2563EB" }} />
                  ) : null}
                </AiaMenuItem>
              );
            })}
          </MenuList>
        </AiaMenu>
      </AiaBox>
    </AiaBox>
  );
}
