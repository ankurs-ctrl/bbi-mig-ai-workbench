/**
 * Stable `data-tour` attribute values for tour anchors.
 * Add matching attributes to UI components as tours are wired up.
 */
export const TOUR_TARGETS = {
  // Screen 1 — Landing
  landingWelcome: "landing-welcome",
  landingGetStarted: "landing-get-started",
  userProfile: "user-profile",

  // Screen 2 — Dashboard & sidebar
  sidebar: "app-sidebar",
  sidebarDashboard: "sidebar-dashboard",
  sidebarAdministration: "sidebar-administration",
  sidebarProjects: "sidebar-projects",
  sidebarMappings: "sidebar-mappings",
  sidebarAiAgent: "sidebar-ai-agent",

  // Projects screen
  projectsHeader: "projects-header",
  projectsNewProject: "projects-new-project",
  projectsGrid: "projects-grid",
  projectsCard: "projects-card",
  projectsCardCoverage: "projects-card-coverage",
  projectsCardStatus: "projects-card-status",
  projectsCardHardcodedValues: "projects-card-hardcoded-values",
  projectsCardMeta: "projects-card-meta",
  projectsSummaryFooter: "projects-summary-footer",

  // Mappings screen
  mappingsHeader: "mappings-header",
  mappingsNewMapping: "mappings-new-mapping",
  mappingsStatusFilters: "mappings-status-filters",
  mappingsSort: "mappings-sort",
  mappingsProjectFilter: "mappings-project-filter",
  mappingsSearch: "mappings-search",
  mappingsTable: "mappings-table",
  mappingsColumnMapping: "mappings-column-mapping",
  mappingsColumnAiSummary: "mappings-column-ai-summary",
  mappingsColumnCreatedBy: "mappings-column-created-by",
  mappingsOpenButton: "mappings-open-button",
  mappingsFooter: "mappings-footer",

  // Administration — sidebar & User Management
  adminSidebar: "admin-sidebar",
  adminNavUserManagement: "admin-nav-user-management",
  adminNavAuditLog: "admin-nav-audit-log",
  adminNavOwnershipTransfer: "admin-nav-ownership-transfer",
  adminNavMappingLocks: "admin-nav-mapping-locks",
  adminNavScreenPermissions: "admin-nav-screen-permissions",
  adminNavPerformance: "admin-nav-performance",
  adminPageHeader: "admin-page-header",
  adminAddUser: "admin-add-user",
  adminUsersTable: "admin-users-table",
  adminUsersColumnFilters: "admin-users-column-filters",
  adminUsersPagination: "admin-users-pagination",
  adminUserEditProfile: "admin-user-edit-profile",

  // Screen 3 — New Mapping modal
  newMappingModal: "new-mapping-modal",
  newMappingSqlUpload: "new-mapping-sql-upload",
  newMappingExcelUpload: "new-mapping-excel-upload",
  newMappingManual: "new-mapping-manual",
  newMappingCancel: "new-mapping-cancel",
  newMappingBack: "new-mapping-back",
  newMappingTableHints: "new-mapping-table-hints",
  newMappingProject: "new-mapping-project",
  newMappingManualDetails: "new-mapping-manual-details",
  newMappingProceed: "new-mapping-proceed",

  // New Mapping — choose a file
  newMappingExistingFilesTab: "new-mapping-existing-files-tab",
  newMappingUploadNewFileTab: "new-mapping-upload-new-file-tab",
  newMappingFilePanel: "new-mapping-file-panel",
  newMappingBrowseFiles: "new-mapping-browse-files",

  // New Mapping — review the uploaded file
  newMappingUploadSummary: "new-mapping-upload-summary",
  newMappingUploadNotice: "new-mapping-upload-notice",
  newMappingReviewExplanation: "new-mapping-review-explanation",
  newMappingValueConflicts: "new-mapping-value-conflicts",
  newMappingViewSql: "new-mapping-view-sql",
  newMappingReviewCoverage: "new-mapping-review-coverage",
  newMappingReviewTables: "new-mapping-review-tables",
  newMappingReviewColumns: "new-mapping-review-columns",
  newMappingReviewFirmValues: "new-mapping-review-firm-values",
  newMappingReviewRelationships: "new-mapping-review-relationships",
  newMappingReviewDerivedSources: "new-mapping-review-derived-sources",
  newMappingReviewKnowledgeGraph: "new-mapping-review-knowledge-graph",
  newMappingReviewBody: "new-mapping-review-body",
  newMappingContinueEditing: "new-mapping-continue-editing",
  newMappingSubmitLearning: "new-mapping-submit-learning",

  // New Mapping — edit the uploaded SQL
  newMappingSqlEditor: "new-mapping-sql-editor",
  newMappingWrapLines: "new-mapping-wrap-lines",
  newMappingSqlCopy: "new-mapping-sql-copy",
  newMappingParseSql: "new-mapping-parse-sql",

  // New Project modal
  newProjectDomainSourceCrm: "new-project-domain-source-crm",
  newProjectSetup: "new-project-setup",
  newProjectBusinessDomain: "new-project-business-domain",
  newProjectIntendedOutcome: "new-project-intended-outcome",
  newProjectBusinessProcess: "new-project-business-process",

  // Screen 4–5 — STTM table selection
  sttmHeader: "sttm-header",
  sttmStepper: "sttm-stepper",
  sttmSourceSelection: "sttm-source-selection",
  sttmTargetSelection: "sttm-target-selection",
  sttmDerivedSources: "sttm-derived-sources",
  sttmAddDerived: "sttm-add-derived",
  sttmNextButton: "sttm-next-button",
  sttmAddJoin: "sttm-add-join",
  sttmQueryPreview: "sttm-query-preview",
  /** Select Tables: Join Definitions section and the Data Preview / Data Lineage tabs. */
  sttmJoinDefinitions: "sttm-join-definitions-panel",
  sttmSelectTablesDataPreviewTab: "sttm-select-tables-data-preview-tab",
  sttmSelectTablesDataLineageTab: "sttm-select-tables-data-lineage-tab",
  sttmSelectTablesTab: "sttm-select-tables-tab",
  sttmSelectTablesSqlTab: "sttm-select-tables-sql-tab",

  // Select Tables tab — workspace panels
  sttmSourceTablesSearch: "sttm-source-tables-search",
  sttmDrivingTableLine: "sttm-driving-table-line",
  sttmCteSourcesPanel: "sttm-cte-sources-panel",
  sttmTargetTablesPanel: "sttm-target-tables-panel",
  sttmJoinTypeFilter: "sttm-join-type-filter",
  sttmFilterTabs: "sttm-filter-tabs",

  // Select Tables — SQL tab
  sttmSqlViewToggle: "sttm-sql-view-toggle",
  sttmSqlReset: "sttm-sql-reset",
  sttmSqlValidateRun: "sttm-sql-validate-run",
  sttmSqlSyncUp: "sttm-sql-sync-up",
  sttmSqlCopy: "sttm-sql-copy",

  // Select Tables — Data Preview tab
  sttmSelectTablesDataPreviewPanel: "sttm-select-tables-data-preview-panel",
  sttmDataPreviewColumns: "sttm-data-preview-columns",
  sttmDataPreviewGoToSql: "sttm-data-preview-go-to-sql",

  // Select Tables — Table Relationships tab
  sttmTableRelationshipsPanel: "sttm-table-relationships-panel",
  sttmRelationshipsLegend: "sttm-relationships-legend",

  // Join Definitions modal
  sttmJoinDrivingTab: "sttm-join-driving-tab",
  sttmJoinAdditionalTab: "sttm-join-additional-tab",
  sttmJoinRecommendationsTab: "sttm-join-recommendations-tab",
  sttmJoinCardActions: "sttm-join-card-actions",
  sttmAddGroup: "sttm-add-group",
  sttmAiAssistant: "sttm-ai-assistant",
  sttmDrivingBadge: "sttm-driving-badge",
  sttmSelectedSourceTable: "sttm-selected-source-table",
  sttmClearAllSource: "sttm-clear-all-source",
  sttmClearAllTarget: "sttm-clear-all-target",
  sttmClearAllDerived: "sttm-clear-all-derived",

  // Screen 6 — Add Derived Table modal
  derivedSourceName: "derived-source-name",
  derivedAvailableTables: "derived-available-tables",
  derivedSqlViewTab: "derived-sql-view-tab",
  derivedColumnsPreviewTab: "derived-columns-preview-tab",
  derivedFunctionLibraryRoot: "derived-function-library-root",
  derivedFunctionLibrary: "derived-function-library",
  derivedFunctionPanel: "derived-function-panel",
  derivedValidateSql: "derived-validate-sql",
  derivedAddTable: "derived-add-table",

  // Screen 7–8 — Mapping
  sttmSourceColumnsPanel: "sttm-source-columns-panel",
  sttmMappingGrid: "sttm-mapping-grid",
  sttmTargetColumn: "sttm-target-column",
  sttmSourceColumn: "sttm-source-column",
  sttmTransformRuleColumn: "sttm-transform-rule-column",
  sttmNlRuleColumn: "sttm-nl-rule-column",
  sttmConfidenceGroups: "sttm-confidence-groups",
  sttmSqlPreviewTab: "sttm-sql-preview-tab",
  sttmDataPreviewTab: "sttm-data-preview-tab",
  sttmDataLineageTab: "sttm-data-lineage-tab",
  sttmAutoMapButton: "sttm-auto-map-button",
  sttmMappingProgress: "sttm-mapping-progress",
  sttmConfidenceScore: "sttm-confidence-score",
  sttmPreprocessButton: "sttm-preprocess-button",
  sttmDescriptionAi: "sttm-description-ai",
  sttmMappedStatus: "sttm-mapped-status",

  // Pre-processing modal
  preprocessSourceTables: "preprocess-source-tables",
  preprocessSqlEditor: "preprocess-sql-editor",
  preprocessCustomRuleLibrary: "preprocess-custom-rule-library",
  preprocessFunctionLibraryRoot: "preprocess-function-library-root",
  preprocessFunctionLibrary: "preprocess-function-library",
  preprocessFunctionTabs: "preprocess-function-tabs",
  preprocessApplyRule: "preprocess-apply-rule",
  preprocessCancel: "preprocess-cancel",

  // Screen 10 — Publish actions
  sttmRowSelectionBar: "sttm-row-selection-bar",
  sttmMarkMapped: "sttm-mark-mapped",
  sttmPublishRowMapping: "sttm-publish-row-mapping",

  // Screen 11 — SQL Preview
  sttmCopySql: "sttm-copy-sql",
  sttmEditSql: "sttm-edit-sql",
  sttmCompileValidate: "sttm-compile-validate",
  sttmOptimizeSql: "sttm-optimize-sql",
  sttmRunPreview: "sttm-run-preview",
  sttmSqlPreviewPanel: "sttm-sql-preview-panel",

  // Mapping tabs — Data Preview / Data Lineage (tab-specific tours)
  sttmDataPreviewPanel: "sttm-data-preview-panel",
  sttmDataLineagePanel: "sttm-data-lineage-panel",

  // Step 3 — Final Mapping & Summary
  sttmSummaryAiSummary: "sttm-summary-ai-summary",
  sttmSummaryExcel: "sttm-summary-excel",
  sttmSummarySql: "sttm-summary-sql",
  sttmSummaryPublishMapping: "sttm-summary-publish-mapping",
  sttmDbtConversionPanel: "sttm-dbt-conversion-panel",
  sttmSummaryPushToGit: "sttm-summary-push-to-git",
  sttmTestCasesPanel: "sttm-test-cases-panel",
} as const;

export type TourTarget = (typeof TOUR_TARGETS)[keyof typeof TOUR_TARGETS];

export function tourSelector(target: TourTarget): string {
  return `[data-tour="${target}"]`;
}
