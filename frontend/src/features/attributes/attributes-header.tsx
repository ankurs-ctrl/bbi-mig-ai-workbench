"use client";

import { AiaBox, AiaButton, AiaStack } from "@/components/ui";
import { AiaText } from "@/components/ui/aia-text";
import { AddRoundedIcon, DeleteOutlinedIcon, FileUploadOutlinedIcon } from "@/utils/icons";
import { SECTION_TITLE_SX, SECONDARY_TEXT_SX } from "@/config/typography-tokens";

type AttributesHeaderProps = {
  projectName: string;
  selectedCount?: number;
  canEdit?: boolean;
  onImportAttributes: () => void;
  onCreateAttribute: () => void;
  /** Inside the project screen the page already names the project, so only the actions show. */
  hideTitle?: boolean;
  onDeleteSelected?: () => void;
};

export default function AttributesHeader({
  projectName,
  selectedCount = 0,
  canEdit = true,
  onImportAttributes,
  onCreateAttribute,
  hideTitle = false,
  onDeleteSelected,
}: AttributesHeaderProps) {
  return (
    <AiaBox
      sx={{
        display: "flex",
        flexDirection: { xs: "column", sm: "row" },
        alignItems: { xs: "flex-start", sm: "flex-start" },
        justifyContent: hideTitle ? "flex-end" : "space-between",
        gap: 2,
      }}
    >
      {hideTitle ? null : <AiaBox>
        <AiaText sx={{ ...SECTION_TITLE_SX, letterSpacing: "-0.02em" }}>
          Firm Value
        </AiaText>
        <AiaText sx={{ ...SECONDARY_TEXT_SX, mt: 0.75 }}>
          {projectName || "Unknown project"}
        </AiaText>
      </AiaBox>}

      {canEdit ? (
      <AiaStack direction="row" spacing={1.25} sx={{ flexShrink: 0, flexWrap: "wrap" }}>
        {selectedCount > 0 ? (
          <AiaButton
            variant="outlined"
            color="error"
            size="medium"
            startIcon={<DeleteOutlinedIcon sx={{ fontSize: 18 }} />}
            onClick={onDeleteSelected}
          >
            {`Delete selected (${selectedCount})`}
          </AiaButton>
        ) : null}
        <AiaButton
          variant="outlined"
          color="primary"
          size="medium"
          startIcon={<FileUploadOutlinedIcon sx={{ fontSize: 18 }} />}
          onClick={onImportAttributes}
          sx={{
            borderColor: "#E5E7EB",
            color: "var(--aia-text-color)",
            bgcolor: "#FFFFFF",
            "&:hover": {
              borderColor: "#D1D5DB",
              bgcolor: "#F9FAFB",
            },
          }}
        >
          Import Attributes
        </AiaButton>
        <AiaButton
          variant="contained"
          color="primary"
          size="medium"
          startIcon={<AddRoundedIcon sx={{ fontSize: 18 }} />}
          onClick={onCreateAttribute}
        >
          Create Attribute
        </AiaButton>
      </AiaStack>
      ) : null}
    </AiaBox>
  );
}
