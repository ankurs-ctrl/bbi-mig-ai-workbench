import type { TourDefinition } from "../types/tour.types";
import { TOUR_TARGETS, tourSelector } from "../constants/tour-targets";

const ROUTE = "/sttm/builder/new";

export const sttmSelectTablesSqlTour: TourDefinition = {
  id: "sttm-select-tables-sql",
  label: "STTM — Select Tables · SQL",
  description: "Review, edit, validate and sync the source query built on the Select Tables tab.",
  routes: [ROUTE],
  steps: [
    {
      id: "sttm-select-tables-sql-editor",
      screen: "Screen 4",
      title: "SQL",
      body: "This tab shows the source query built from your selected source tables, CTEs, joins and filter conditions. It updates as you change the Select Tables tab. You can also edit the SQL here; table and column names are suggested as you type.",
      target: tourSelector(TOUR_TARGETS.sttmQueryPreview),
      placement: "center",
      route: ROUTE,
    },

    {
      id: "sttm-select-tables-sql-validate-run",
      screen: "Screen 4",
      title: "Validate & Run",
      body: "Checks the query in Snowflake and fetches sample rows. If the query is valid, the Data Preview tab opens with the results; if not, the error is shown under the editor.",
      target: tourSelector(TOUR_TARGETS.sttmSqlValidateRun),
      placement: "bottom",
      route: ROUTE,
    },
    {
      id: "sttm-select-tables-sql-sync-up",
      screen: "Screen 4",
      title: "Sync Up",
      body: "After you edit the SQL and it passes Validate & Run, Sync Up applies your edits back to the workspace: tables, joins and filters are updated to match. Until you sync, edited SQL is not used, and Next stays blocked. It shows 'Already in sync' when there is nothing to apply.",
      target: tourSelector(TOUR_TARGETS.sttmSqlSyncUp),
      placement: "bottom",
      route: ROUTE,
    },
    {
      id: "sttm-select-tables-sql-copy",
      screen: "Screen 4",
      title: "Copy SQL",
      body: "Copies the query to your clipboard.",
      target: tourSelector(TOUR_TARGETS.sttmSqlCopy),
      placement: "left",
      route: ROUTE,
    },
  ],
};
