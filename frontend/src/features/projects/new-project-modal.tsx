"use client";
import {scopedStorageKey} from '@/services/session-cache-scope';
import ProjectDescription from "./project-description";
import { AiaBox, AiaButton, AiaIconButton, AiaSelect, AiaStack, AiaInput, useAiaAssistantDock } from '@/components/ui';
import { AiaText } from '@/components/ui/aia-text';

import { useEffect, useMemo, useState } from "react";
import {
  CheckRoundedIcon,
  CloseOutlinedIcon,
  FolderOutlinedIcon,
} from "@/utils/icons";

import {
  DEFAULT_PROJECT_COLOR_ID,
  PROJECT_COLOR_OPTIONS,
  getProjectColorById,
} from "./project-color-options";
import type { ProjectItem } from "./projects-data";
import { createProjectItem } from "./project-utils";
import { listProjectTemplates, type ProjectTemplateRecord } from "@/services/projectService";
import { TOUR_TARGETS } from "@/features/tour/constants/tour-targets";
import { useTour } from "@/features/tour/engine/tour-context";

type NewProjectModalProps = {
  open: boolean;
  onClose: () => void;
  onCreate: (project: ProjectItem) => void | Promise<void>;
  availableProjects?: Array<Pick<ProjectItem, "id" | "name">>;
};

const fieldLabelSx = {
  fontSize: 10,
  fontWeight: 700,
  letterSpacing: "0.08em",
  color: "#94A3B8",
  mb: 0.75,
} as const;

const inputSx = {
  "& .MuiOutlinedInput-root": {
    borderRadius: "10px",
    fontSize: 14,
    color: "var(--aia-text-color)",
    backgroundColor: "#FFFFFF",
    "& fieldset": {
      borderColor: "#E5E7EB",
    },
    "&:hover fieldset": {
      borderColor: "#C7D2FE",
    },
    "&.Mui-focused fieldset": {
      borderColor: "#818CF8",
      borderWidth: "1px",
    },
  },
  "& .MuiInputBase-input::placeholder": {
    color: "#94A3B8",
    opacity: 1,
  },
} as const;

function newBootstrapKey() {
  return typeof crypto !== "undefined" && crypto.randomUUID
    ? crypto.randomUUID()
    : `project-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export default function NewProjectModal({ open, onClose, onCreate, availableProjects = [] }: NewProjectModalProps) {
  const { registerModalTour, startTour } = useTour();
  const [projectName, setProjectName] = useState("");
  const [description, setDescription] = useState("");
  const [domain, setDomain] = useState("");
  const [intendedOutcome, setIntendedOutcome] = useState("");
  const [businessProcess, setBusinessProcess] = useState("");
  const [owner, setOwner] = useState("");
  const [linkedProjectIds, setLinkedProjectIds] = useState<string[]>([]);
  const [selectedColorId, setSelectedColorId] = useState(DEFAULT_PROJECT_COLOR_ID);
  const [isCreating, setIsCreating] = useState(false);
  const [templates, setTemplates] = useState<ProjectTemplateRecord[]>([]);
  const [templateId, setTemplateId] = useState("CRM_MIGRATION");
  const [sourceSystemKey, setSourceSystemKey] = useState("");
  const [bootstrapMode, setBootstrapMode] = useState<"AUTO" | "EMPTY">("AUTO");
  const [selectedTargetTables, setSelectedTargetTables] = useState<string[]>([]);
  const [createError, setCreateError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      registerModalTour(null);
      return;
    }
    registerModalTour("new-project");
    return () => registerModalTour(null);
  }, [open, registerModalTour]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    listProjectTemplates()
      .then((items) => {
        if (!cancelled) {
          setTemplates(items);
          if (items[0]) {
            setTemplateId(items[0].template_id);
            setSelectedTargetTables(items[0].available_targets.map(target => target.table_name));
          }
        }
      })
      .catch(() => {
        if (!cancelled) setTemplates([]);
      });
    return () => { cancelled = true; };
  }, [open]);

  const selectedTemplate = templates.find((item) => item.template_id === templateId);

  const resetForm = () => {
    setProjectName("");
    setDescription("");
    setDomain("");
    setIntendedOutcome("");
    setBusinessProcess("");
    setOwner("");
    setLinkedProjectIds([]);
    setSelectedColorId(DEFAULT_PROJECT_COLOR_ID);
    setTemplateId("CRM_MIGRATION");
    setSourceSystemKey("");
    setBootstrapMode("AUTO");
    setSelectedTargetTables([]);
    setCreateError(null);
  };

  const selectedColor = useMemo(
    () => getProjectColorById(selectedColorId),
    [selectedColorId],
  );

  const canCreate = Boolean(
    projectName.trim()
    && description.trim()
    && sourceSystemKey.trim()
    && (bootstrapMode === "EMPTY" || Boolean(selectedTemplate?.available_targets.length && selectedTargetTables.length))
  );
  const previewName = projectName.trim() || "Project Name";
  const previewDescription = description.trim();

  const handleClose = () => {
    onClose();
    if (!createError && !isCreating) resetForm();
  };

  const handleCreate = async () => {
    if (!canCreate) {
      return;
    }

    setIsCreating(true);
    const pendingKey = scopedStorageKey('pending-project:' + JSON.stringify([projectName.trim(), description, domain, intendedOutcome, businessProcess, owner, linkedProjectIds, selectedColorId, templateId, sourceSystemKey, [...selectedTargetTables].sort(), bootstrapMode]));
    const requestKey = window.sessionStorage.getItem(pendingKey) || newBootstrapKey();
    window.sessionStorage.setItem(pendingKey, requestKey);
    try {
      await onCreate(
        createProjectItem({
          name: projectName,
          description,
          color: selectedColor,
          domain,
          intendedOutcome,
          businessProcess,
          owner,
          linkedProjectIds,
          projectTemplateId: templateId,
          sourceSystemKey,
          bootstrapMode,
          selectedTargetTables: bootstrapMode === 'AUTO' ? selectedTargetTables : undefined,
          bootstrapIdempotencyKey: requestKey,
        }),
      );
      window.sessionStorage.removeItem(pendingKey);
      onClose();
      resetForm();
    } catch (error) {
      setCreateError(error instanceof Error ? error.message : 'Project creation failed. Your selections were retained for retry.');
    } finally {
      setIsCreating(false);
    }
  };

  const { dockWidth: assistantDockWidth } = useAiaAssistantDock();
  if (!open) {
    return null;
  }

  return (
    <AiaBox
      role="dialog"
      aria-modal="true"
      aria-label="New Project"
      onClick={(event) => {
        // MUI Select menus render through a React portal. Portal click events
        // still bubble through this component tree, so an unconditional close
        // resets linkedProjectIds immediately after the user selects precedent.
        if (event.target === event.currentTarget) {
          handleClose();
        }
      }}
      sx={{
        position: "fixed",
        inset: 0,
        right: assistantDockWidth ? `${assistantDockWidth}px` : 0,
        zIndex: 1400,
        px: 2,
        py: 4,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        backgroundColor: "rgba(15, 23, 42, 0.42)",
        backdropFilter: "blur(4px)",
      }}
    >
      <AiaBox
        onClick={(event) => event.stopPropagation()}
        sx={{
          width: "100%",
          maxWidth: 520,
          maxHeight: "90vh",
          display: "flex",
          flexDirection: "column",
          borderRadius: "16px",
          border: "1px solid rgba(15, 23, 42, 0.08)",
          boxShadow: "0 30px 60px rgba(15, 23, 42, 0.18)",
          overflow: "hidden",
          backgroundColor: "#FFFFFF",
        }}
      >
        <AiaBox
          sx={{
            display: "flex",
            alignItems: "flex-start",
            justifyContent: "space-between",
            gap: 1.5,
            px: 2.5,
            py: 2,
            borderBottom: "1px solid #EEF2F7",
          }}
        >
          <AiaStack direction="row" spacing={1.25} sx={{ alignItems: "center" }}>
            <AiaBox
              sx={{
                width: 36,
                height: 36,
                borderRadius: "10px",
                bgcolor: "#FFEDD5",
                color: "#EA580C",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                flexShrink: 0,
              }}
            >
              <FolderOutlinedIcon sx={{ fontSize: 18 }} />
            </AiaBox>
            <AiaBox>
              <AiaText sx={{ fontSize: 16, fontWeight: 700, color: "var(--aia-text-color)", lineHeight: 1.2 }}>
                New Project
              </AiaText>
              <AiaText sx={{ fontSize: 12, color: "#64748B", mt: 0.35, lineHeight: 1.35 }}>
                Create a new project folder to organise your mappings
              </AiaText>
            </AiaBox>
          </AiaStack>

          <AiaStack direction="row" spacing={1} sx={{ alignItems: "center", flexShrink: 0 }}>
            <AiaButton
              variant="contained"
              size="small"
              onClick={() => startTour("new-project")}
              aria-label="Start New Project tour guide"
              sx={{
                textTransform: "none",
                fontWeight: 700,
                fontSize: 11,
                borderRadius: "8px",
                px: 1.25,
                py: 0.4,
                minHeight: 28,
                backgroundColor: "var(--aia-primary-bg-color)",
                color: "var(--aia-primary-bg-text-color)",
                boxShadow: "none",
                "&:hover": {
                  backgroundColor: "var(--aia-primary-bg-hover-color)",
                },
              }}
            >
              Tour Guide
            </AiaButton>
          <AiaIconButton
            onClick={handleClose}
            aria-label="Close"
            sx={{
              width: 32,
              height: 32,
              border: "1px solid #E2E8F0",
              color: "#64748B",
              bgcolor: "#FFFFFF",
              "&:hover": { bgcolor: "#F8FAFC" },
            }}
          >
            <CloseOutlinedIcon sx={{ fontSize: 18 }} />
          </AiaIconButton>
          </AiaStack>
        </AiaBox>

        <AiaBox sx={{ px: 2.5, py: 2.25, overflowY: "auto", minHeight: 0, flex: 1 }}>
          <AiaBox sx={{ mb: 2 }}>
            <AiaText sx={fieldLabelSx}>
              PROJECT NAME{" "}
              <AiaBox component="span" sx={{ color: "#EF4444" }}>
                *
              </AiaBox>
            </AiaText>
            <AiaInput
              fullWidth
              value={projectName}
              onChange={setProjectName}
              placeholder="e.g. Customer 360 Migration"
              sx={inputSx}
            />
          </AiaBox>

          <AiaBox
            data-tour={TOUR_TARGETS.newProjectDomainSourceCrm}
            sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "1fr 1fr" }, gap: 1.5, mb: 2 }}
          >
            <AiaBox>
              <AiaText sx={fieldLabelSx}>PROJECT TEMPLATE *</AiaText>
              <AiaSelect
                value={templateId}
                options={templates.map((item) => ({ value: item.template_id, label: item.label }))}
                placeholder="Select project template"
                onChange={(value) => setTemplateId(String(value))}
                disabled={!templates.length}
              />
            </AiaBox>
            <AiaBox>
              <AiaText sx={fieldLabelSx}>SOURCE CRM *</AiaText>
              <AiaSelect
                value={sourceSystemKey}
                options={(selectedTemplate?.source_systems ?? []).map((value) => ({
                  value,
                  label: value.charAt(0) + value.slice(1).toLowerCase(),
                }))}
                placeholder="Select source CRM"
                onChange={(value) => setSourceSystemKey(String(value))}
                disabled={!selectedTemplate}
              />
            </AiaBox>
          </AiaBox>

          <AiaBox data-tour={TOUR_TARGETS.newProjectSetup} sx={{ mb: 2 }}>
            <AiaText sx={fieldLabelSx}>PROJECT SETUP *</AiaText>
            <AiaSelect
              value={bootstrapMode}
              options={[
                { value: "AUTO", label: "Create target mappings automatically" },
                { value: "EMPTY", label: "Create empty project" },
              ]}
              onChange={(value) => setBootstrapMode(String(value) as "AUTO" | "EMPTY")}
            />
            {selectedTemplate ? (
              <AiaText sx={{ mt: 0.75, fontSize: 11, color: '#64748B', lineHeight: 1.45 }}>
                {selectedTemplate.target_database}.{selectedTemplate.target_schema}: {selectedTemplate.available_targets.length} approved target table(s) available
                {selectedTemplate.missing_targets.length ? `, ${selectedTemplate.missing_targets.length} missing` : ""}.
              </AiaText>
            ) : null}
            {/* Automatic setup needs at least one approved target table; say why Create Project stays disabled. */}
            {selectedTemplate && bootstrapMode === "AUTO" && !selectedTemplate.available_targets.length ? (
              <AiaText role="alert" sx={{ mt: 0.5, fontSize: 13, color: '#DC2626', lineHeight: 1.45 }}>
                <AiaBox component="span" sx={{ textDecoration: 'underline', mr: 0.5 }}>NOTE:</AiaBox> No approved target tables are available for this template, so mappings can&apos;t be created
                automatically. Choose &quot;Create empty project&quot; or get the target tables approved.
              </AiaText>
            ) : null}
          </AiaBox>

          {bootstrapMode === 'AUTO' && selectedTemplate?.available_targets.length ? (
            <AiaBox sx={{ mb: 2 }}>
              <AiaText sx={fieldLabelSx}>TARGET TABLES *</AiaText>
              <AiaSelect multiple value={selectedTargetTables}
                options={selectedTemplate.available_targets.map(target => ({value: target.table_name, label: target.table_name}))}
                onChange={value => setSelectedTargetTables(Array.isArray(value) ? value.map(String) : [])}
              />
              <AiaText sx={{ mt: 0.75, fontSize: 11, color: '#64748B' }}>
                {selectedTargetTables.length} mapping(s) will be created, one per selected target table.
              </AiaText>
            </AiaBox>
          ) : null}
          {createError ? <AiaText role="alert" sx={{ color: '#B91C1C', mb: 2 }}>{createError}</AiaText> : null}
          <AiaBox sx={{ mb: 2 }}>
            <AiaText sx={fieldLabelSx}>DESCRIPTION *</AiaText>
            <AiaInput
              fullWidth
              multiline
              minRows={3}
              value={description}
              onChange={setDescription}
              placeholder="e.g. Consolidate CRM and billing data into a trusted customer model"
              sx={inputSx}
            />
          </AiaBox>

          <AiaBox sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "1fr 1fr" }, gap: 1.5, mb: 2 }}>
            <AiaBox data-tour={TOUR_TARGETS.newProjectBusinessDomain}>
              <AiaText sx={fieldLabelSx}>BUSINESS DOMAIN (optional)</AiaText>
              <AiaInput
                fullWidth
                value={domain}
                onChange={setDomain}
                placeholder="e.g. Retail banking"
                sx={inputSx}
              />
            </AiaBox>
            <AiaBox>
              <AiaText sx={fieldLabelSx}>OWNER (optional)</AiaText>
              <AiaInput
                fullWidth
                value={owner}
                onChange={setOwner}
                placeholder="e.g. Customer Data Office"
                sx={inputSx}
              />
            </AiaBox>
          </AiaBox>

          <AiaBox data-tour={TOUR_TARGETS.newProjectIntendedOutcome} sx={{ mb: 2 }}>
            <AiaText sx={fieldLabelSx}>INTENDED OUTCOME (optional)</AiaText>
            <AiaInput
              fullWidth
              value={intendedOutcome}
              onChange={setIntendedOutcome}
              placeholder="e.g. A publish-ready customer mapping for analytics and operations"
              sx={inputSx}
            />
          </AiaBox>

          <AiaBox data-tour={TOUR_TARGETS.newProjectBusinessProcess} sx={{ mb: 2 }}>
            <AiaText sx={fieldLabelSx}>IMPORTANT BUSINESS PROCESS (optional)</AiaText>
            <AiaInput
              fullWidth
              value={businessProcess}
              onChange={setBusinessProcess}
              placeholder="e.g. Customer onboarding and account servicing"
              sx={inputSx}
            />
            <AiaText sx={{ mt: 0.75, fontSize: 11, color: '#94A3B8', lineHeight: 1.45 }}>
              Domain, outcome and process are shared with the mapping agents as business context and stored with what they learn from this project.
            </AiaText>
          </AiaBox>

          {availableProjects.length ? (
            <AiaBox sx={{ mb: 2 }}>
              <AiaText sx={fieldLabelSx}>REUSE KNOWLEDGE FROM (optional)</AiaText>
              <AiaSelect
                multiple
                value={linkedProjectIds}
                options={availableProjects.map((project) => ({
                  value: project.id,
                  label: project.name,
                }))}
                placeholder="Select precedent projects"
                onChange={(value) => setLinkedProjectIds(Array.isArray(value) ? value : [])}
              />
              <AiaText sx={{ mt: 0.75, fontSize: 11, color: '#94A3B8', lineHeight: 1.45 }}>
                Validated mappings, joins, transformations, and derived-source patterns from selected projects may be reused. Project-specific values remain excluded.
              </AiaText>
            </AiaBox>
          ) : null}

          <AiaBox sx={{ mb: 2 }}>
            <AiaText sx={fieldLabelSx}>PROJECT COLOUR</AiaText>
            <AiaBox sx={{ display: "flex", flexWrap: "wrap", gap: 1.1 }}>
              {PROJECT_COLOR_OPTIONS.map((color) => {
                const selected = selectedColorId === color.id;

                return (
                  <AiaIconButton
                    key={color.id}
                    aria-label={color.label}
                    aria-pressed={selected}
                    onClick={() => setSelectedColorId(color.id)}
                    sx={{
                      width: 28,
                      height: 28,
                      p: 0,
                      bgcolor: color.color,
                      border: selected ? `2px solid ${color.color}` : "2px solid transparent",
                      boxShadow: selected
                        ? `0 0 0 2px #FFFFFF, 0 0 0 4px ${color.color}`
                        : "none",
                      "&:hover": {
                        bgcolor: color.color,
                        opacity: 0.92,
                      },
                    }}
                  >
                    {selected ? <CheckRoundedIcon sx={{ fontSize: 14, color: "#FFFFFF" }} /> : null}
                  </AiaIconButton>
                );
              })}
            </AiaBox>
          </AiaBox>

          <AiaBox
            sx={{
              borderRadius: "12px",
              border: "1px solid #E5E7EB",
              borderTop: `4px solid ${selectedColor.color}`,
              overflow: "hidden",
              bgcolor: "#FFFFFF",
            }}
          >
            <AiaBox sx={{ display: "flex", alignItems: "flex-start", gap: 1.25, p: 1.5 }}>
              <AiaBox
                sx={{
                  width: 36,
                  height: 36,
                  borderRadius: "10px",
                  bgcolor: selectedColor.bg,
                  color: selectedColor.color,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  flexShrink: 0,
                }}
              >
                <FolderOutlinedIcon sx={{ fontSize: 18 }} />
              </AiaBox>
              <AiaBox sx={{ minWidth: 0 }}>
                <AiaText
                  sx={{
                    fontSize: 14,
                    fontWeight: 700,
                    color: projectName.trim() ? "var(--aia-text-color)" : "#64748B",
                    lineHeight: 1.25,
                  }}
                >
                  {previewName}
                </AiaText>
                <ProjectDescription
                  text={previewDescription}
                  sx={{ mt: 0.35, fontSize: 12, color: "#94A3B8", lineHeight: 1.4 }}
                />
              </AiaBox>
            </AiaBox>
          </AiaBox>
        </AiaBox>

        <AiaBox
          sx={{
            px: 2.5,
            py: 1.75,
            borderTop: "1px solid #EEF2F7",
            display: "flex",
            justifyContent: "flex-end",
            gap: 1,
            backgroundColor: "#FFFFFF",
          }}
        >
          <AiaButton
            variant="outlined"
            onClick={handleClose}
            sx={{
              minWidth: 96,
              height: 38,
              borderRadius: "10px",
              borderColor: "#E5E7EB",
              color: "#374151",
              fontSize: 13,
              fontWeight: 600,
              textTransform: "none",
              "&:hover": {
                borderColor: "#D1D5DB",
                bgcolor: "#F9FAFB",
              },
            }}
          >
            Cancel
          </AiaButton>
          <AiaButton
            variant="contained"
            disabled={!canCreate || isCreating}
            onClick={handleCreate}
            sx={{
              minWidth: 132,
              height: 38,
              borderRadius: "10px",
              textTransform: "none",
              fontSize: 13,
              fontWeight: 700,
              boxShadow: "none",
              bgcolor: canCreate && !isCreating ? "#111827" : "#E5E7EB",
              color: canCreate && !isCreating ? "#FFFFFF" : "#94A3B8",
              border: canCreate && !isCreating ? "1px solid #111827" : "1px solid #E5E7EB",
              "&:hover": {
                bgcolor: canCreate && !isCreating ? "#1F2937" : "#E5E7EB",
                boxShadow: "none",
              },
              "&.Mui-disabled": {
                bgcolor: "#E5E7EB",
                color: "#94A3B8",
                borderColor: "#E5E7EB",
              },
            }}
          >
            {isCreating ? "Creating..." : "Create Project"}
          </AiaButton>
        </AiaBox>
      </AiaBox>
    </AiaBox>
  );
}
