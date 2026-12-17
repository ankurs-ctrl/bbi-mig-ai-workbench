"use client";

import { useAppSelector } from "@/store/hooks";
import { currentMappingIsValidated, mappingValidationUsesProjectValues } from "./mapping-validation";
import { useProjectAttributes } from "@/features/sttm/mapping/use-project-attributes";
import type { SttmBuilderState } from "../store/sttm-builder-slice";

/** Client freshness check only. Publication independently validates on the server. */
export function useMappingValidationStatus() {
  const builder = useAppSelector((state) => state.sttmBuilder);
  const requiresValues = mappingValidationUsesProjectValues(builder);
  const { isLoadingProjectAttributes, projectAttributesError } = useProjectAttributes(requiresValues ? builder.activeProjectId : null);
  const input = (state: SttmBuilderState) => ({ ...state,
    projectId: state.activeProjectId, semanticContext: state.semanticContextItems });
  const isCurrent = (state: SttmBuilderState) => state.openSttmStatus !== "loading"
    && (!mappingValidationUsesProjectValues(state) || (
      requiresValues && state.activeProjectId === builder.activeProjectId
      && !isLoadingProjectAttributes && !projectAttributesError
    ))
    && currentMappingIsValidated(input(state));
  return {
    isValidated: isCurrent(builder),
    isCurrent,
  };
}
