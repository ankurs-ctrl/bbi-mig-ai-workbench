import type { TourDefinition, TourStep } from "../types/tour.types";
import { TOUR_TARGETS, tourSelector } from "../constants/tour-targets";

const ROUTES = ["/dashboard", "/projects", "/mappings"];

/** Every New Mapping step sits on the dialog, above the page. */
function modalStep(step: Omit<TourStep, "isModal" | "requiresState">): TourStep {
  return { ...step, isModal: true, requiresState: "modal-open" };
}

const backStep = (body: string) =>
  modalStep({
    id: "new-mapping-back",
    screen: "Screen 3",
    title: "Back",
    body,
    target: tourSelector(TOUR_TARGETS.newMappingBack),
    placement: "bottom",
  });

const cancelStep = modalStep({
  id: "new-mapping-cancel",
  screen: "Screen 3",
  title: "Cancel",
  body: "Closes the New Mapping dialog without creating a mapping.",
  target: tourSelector(TOUR_TARGETS.newMappingCancel),
  placement: "top",
});

/** Stage 1 — choose how to create the mapping. */
export const newMappingTour: TourDefinition = {
  id: "new-mapping",
  label: "New Mapping",
  description: "Choose how to create a source-to-target mapping.",
  routes: ROUTES,
  steps: [
    modalStep({
      id: "new-mapping-intro",
      screen: "Screen 3",
      title: "New Mapping",
      body: "Choose how to create the mapping: generate it from a SQL file, import a mapping spreadsheet, or build it step by step. Click Tour Guide at any stage of this dialog for help with that stage.",
      placement: "center",
    }),
    modalStep({
      id: "new-mapping-sql-upload",
      screen: "Screen 3",
      title: "SQL Upload",
      body: "Generate the mapping from an existing SQL transformation script. Pick a SQL file you uploaded before or upload a new one; the query is parsed into source tables, columns, joins, CTEs and firm values for you to review before continuing.",
      target: tourSelector(TOUR_TARGETS.newMappingSqlUpload),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-excel-upload",
      screen: "Screen 3",
      title: "Upload Excel File",
      body: "Import an existing mapping spreadsheet (.xlsx, .xls or .csv). The STTM grid is populated from the file for review.",
      target: tourSelector(TOUR_TARGETS.newMappingExcelUpload),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-manual",
      screen: "Screen 3",
      title: "Build Mapping Manually",
      body: "Build the mapping from scratch in the guided workflow: select source and target tables, define joins, and map columns, with AI assistance throughout.",
      target: tourSelector(TOUR_TARGETS.newMappingManual),
      placement: "bottom",
    }),

    modalStep({
      id: "new-mapping-proceed",
      screen: "Screen 3",
      title: "Choose File / Build Mapping",
      body: "For SQL or Excel, Choose File opens the file picker. For a manual mapping, Build Mapping creates the mapping and opens the STTM Builder. Active once an option and a project are selected (and, for a manual mapping, its name and description).",
      target: tourSelector(TOUR_TARGETS.newMappingProceed),
      placement: "top",
    }),
    cancelStep,
  ],
};

/** Stage 2 (SQL) — pick a saved SQL file or upload a new one. */
export const newMappingSqlPickerTour: TourDefinition = {
  id: "new-mapping-sql-picker",
  label: "New Mapping — Choose a SQL file",
  description: "Reuse a saved SQL file or upload a new one.",
  routes: ROUTES,
  steps: [
    modalStep({
      id: "new-mapping-existing-files-tab",
      screen: "Screen 3",
      title: "Existing Files",
      body: "SQL files already uploaded to this project. Click a file to open its review again without uploading it a second time. If none are listed, use Upload a File.",
      target: tourSelector(TOUR_TARGETS.newMappingExistingFilesTab),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-upload-new-file-tab",
      screen: "Screen 3",
      title: "Upload New File",
      body: "Upload a SQL file from your computer: drop it on the box or click Browse Files. One .sql file, up to 5 MB.",
      target: tourSelector(TOUR_TARGETS.newMappingUploadNewFileTab),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-file-panel",
      screen: "Screen 3",
      title: "File list / drop area",
      body: "Shows the saved files or the drop area, depending on the selected tab. After a file is chosen it is parsed, which can take a moment, and the review screen opens.",
      target: tourSelector(TOUR_TARGETS.newMappingFilePanel),
      placement: "top",
    }),
    backStep("Returns to the option selection without choosing a file."),
    cancelStep,
  ],
};

/** Stage 2 (Excel) — upload a mapping spreadsheet. */
export const newMappingExcelPickerTour: TourDefinition = {
  id: "new-mapping-excel-picker",
  label: "New Mapping — Choose an Excel file",
  description: "Upload a mapping spreadsheet.",
  routes: ROUTES,
  steps: [
    modalStep({
      id: "new-mapping-excel-drop",
      screen: "Screen 3",
      title: "Drop your Excel file",
      body: "Drop a mapping spreadsheet on this box. Accepts one .xlsx, .xls or .csv file, up to 5 MB. When the upload finishes, the review screen opens.",
      target: tourSelector(TOUR_TARGETS.newMappingFilePanel),
      placement: "top",
    }),
    modalStep({
      id: "new-mapping-browse-files",
      screen: "Screen 3",
      title: "Browse Files",
      body: "Pick the spreadsheet from your computer instead of dropping it.",
      target: tourSelector(TOUR_TARGETS.newMappingBrowseFiles),
      placement: "top",
    }),
    backStep("Returns to the option selection without choosing a file."),
    cancelStep,
  ],
};

/** Stage 3 — review what was found in the uploaded file. */
export const newMappingUploadReviewTour: TourDefinition = {
  id: "new-mapping-upload-review",
  label: "New Mapping — Review upload",
  description: "Review the tables, columns, firm values, joins and CTEs found in the uploaded file.",
  routes: ROUTES,
  steps: [
    modalStep({
      id: "new-mapping-upload-summary",
      screen: "Screen 3",
      title: "File uploaded",
      body: "After a SQL file is uploaded it is parsed, and the results are shown on this screen. This line gives a quick count: source tables found, whether the target table was identified ('target bound') or needs review, and the number of target columns.",
      target: tourSelector(TOUR_TARGETS.newMappingUploadSummary),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-view-sql",
      screen: "Screen 3",
      title: "View SQL",
      body: "SQL uploads only. Opens the uploaded SQL in an editor, where you can correct it and parse it again.",
      target: tourSelector(TOUR_TARGETS.newMappingViewSql),
      placement: "left",
    }),
    modalStep({
      id: "new-mapping-upload-notice",
      screen: "Screen 3",
      title: "Review message",
      body: "Shown in orange when something in the SQL needs your attention before you continue, for example a WHERE clause that uses columns without a table name. Fix it in View SQL and parse again. Your uploaded SQL is never changed for you. When there is nothing to review, this message is not shown.",
      target: tourSelector(TOUR_TARGETS.newMappingUploadNotice),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-review-coverage",
      screen: "Screen 3",
      title: "Parse summary",
      body: "Four counts from the parse: Target columns (columns the SQL writes), Physical lineage (target columns traced back to a real source table column), CTEs (WITH blocks in the SQL), and Firm values (SET variables that can be added to the project).",
      target: tourSelector(TOUR_TARGETS.newMappingReviewCoverage),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-review-explanation",
      screen: "Screen 3",
      title: "How this was read",
      body: "A short note on how the review was produced. These results come from the SQL structure itself; FIR (the learning engine) runs a deeper review in the background, using meaning and past mappings. Any extra warning appears in orange under the note.",
      target: tourSelector(TOUR_TARGETS.newMappingReviewExplanation),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-review-tables",
      screen: "Screen 3",
      title: "Tables tab",
      body: "Opens first. Every table referenced in the SQL, with its database and schema, its role (source or target) and how it was looked up. A table that could not be checked in the catalog shows the reason in orange; 'lookup failed' does not mean the table is missing. The list refreshes on its own while the catalog checks finish.",
      target: tourSelector(TOUR_TARGETS.newMappingReviewTables),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-review-columns",
      screen: "Screen 3",
      title: "Columns tab",
      body: "Each target column with the physical source columns it comes from and its transformation rule. Columns whose source could not be traced are flagged so you can check them; their SQL expressions stay editable. 'SQL parser details' at the bottom lists any parser warnings.",
      target: tourSelector(TOUR_TARGETS.newMappingReviewColumns),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-review-firm-values",
      screen: "Screen 3",
      title: "Firm Values tab",
      body: "Snowflake SET variables found in the SQL, with value, type and where they are used. Tick the ones to add to the project as firm values — including declared values the SQL does not use. Each is labelled Selected for project, Available to add, Declared not used, or cannot be added.",
      target: tourSelector(TOUR_TARGETS.newMappingReviewFirmValues),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-review-relationships",
      screen: "Screen 3",
      title: "Relationships tab",
      body: "The joins found in the SQL: the two tables, the join type, the join condition as SQL evidence, and any risk worth checking.",
      target: tourSelector(TOUR_TARGETS.newMappingReviewRelationships),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-review-derived-sources",
      screen: "Screen 3",
      title: "Derived Sources tab",
      body: "The CTEs in the SQL. Select one to see its purpose, inputs, the steps that use it and its output columns; View SQL shows its code. Each CTE is marked either as a reusable derived-source candidate or as an inline SQL step.",
      target: tourSelector(TOUR_TARGETS.newMappingReviewDerivedSources),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-review-knowledge-graph",
      screen: "Screen 3",
      title: "Knowledge Graph tab",
      body: "How data flows through the SQL: physical source tables → CTEs → target table, with counts of the evidence collected for learning.",
      target: tourSelector(TOUR_TARGETS.newMappingReviewKnowledgeGraph),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-review-body",
      screen: "Screen 3",
      title: "Review details",
      body: "The details of the selected tab are shown here. Scroll inside this box to see the full list.",
      target: tourSelector(TOUR_TARGETS.newMappingReviewBody),
      placement: "top",
    }),
    modalStep({
      id: "new-mapping-value-conflicts",
      screen: "Screen 3",
      title: "Firm value conflicts",
      body: "Appears only after you click Continue, when a firm value you selected already exists in the project with a different value. Keep Originals keeps the project's values, Replace All uses the uploaded ones, and Cancel goes back to the review. New values are added either way.",
      target: tourSelector(TOUR_TARGETS.newMappingValueConflicts),
      placement: "top",
    }),
    modalStep({
      id: "new-mapping-continue-editing",
      screen: "Screen 3",
      title: "Continue Editing",
      body: "Creates the mapping from the upload and opens it in the STTM Builder. Reads 'Continue to Target Selection' when no target table was identified. If selected firm values differ from values already in the project, you are asked to Keep Originals or Replace All first.",
      target: tourSelector(TOUR_TARGETS.newMappingContinueEditing),
      placement: "top",
    }),
    modalStep({
      id: "new-mapping-submit-learning",
      screen: "Screen 3",
      title: "Submit for Offline Learning",
      body: "Saves the file for the next offline learning (FIR) cycle instead of creating a mapping now. Submitting does not approve the SQL as a reusable mapping.",
      target: tourSelector(TOUR_TARGETS.newMappingSubmitLearning),
      placement: "top",
    }),
    backStep("Back to Files returns to the file picker so you can choose a different file."),
  ],
};

/** Stage 3b — edit the uploaded SQL and parse it again. */
export const newMappingSqlEditTour: TourDefinition = {
  id: "new-mapping-sql-edit",
  label: "New Mapping — Edit uploaded SQL",
  description: "Correct the uploaded SQL and parse it again.",
  routes: ROUTES,
  steps: [
    modalStep({
      id: "new-mapping-sql-editor",
      screen: "Screen 3",
      title: "Uploaded SQL",
      body: "The SQL from the uploaded file. Edit it here to fix anything the parser could not read, such as a missing schema or an unsupported statement.",
      target: tourSelector(TOUR_TARGETS.newMappingSqlEditor),
      placement: "center",
    }),
    modalStep({
      id: "new-mapping-wrap-lines",
      screen: "Screen 3",
      title: "Wrap Lines",
      body: "Wraps long lines so you can read them without scrolling sideways. Line numbers are hidden while wrapping is on.",
      target: tourSelector(TOUR_TARGETS.newMappingWrapLines),
      placement: "bottom",
    }),
    modalStep({
      id: "new-mapping-sql-copy",
      screen: "Screen 3",
      title: "Copy SQL",
      body: "Copies the SQL to your clipboard.",
      target: tourSelector(TOUR_TARGETS.newMappingSqlCopy),
      placement: "left",
    }),
    modalStep({
      id: "new-mapping-parse-sql",
      screen: "Screen 3",
      title: "Parse SQL",
      body: "Parses your edited SQL again and refreshes the review. Active once you have changed the SQL.",
      target: tourSelector(TOUR_TARGETS.newMappingParseSql),
      placement: "top",
    }),
    backStep("Returns to the review. If you changed the SQL without parsing it, your edits are discarded."),
  ],
};
