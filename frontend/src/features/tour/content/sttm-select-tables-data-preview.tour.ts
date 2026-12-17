import type { TourDefinition } from "../types/tour.types";
import { TOUR_TARGETS, tourSelector } from "../constants/tour-targets";

const ROUTE = "/sttm/builder/new";

export const sttmSelectTablesDataPreviewTour: TourDefinition = {
  id: "sttm-select-tables-data-preview",
  label: "STTM — Select Tables · Data Preview",
  description: "Sample rows returned by the source query.",
  routes: [ROUTE],
  steps: [
    {
      id: "sttm-select-tables-data-preview-panel",
      screen: "Screen 4",
      title: "Data Preview",
      body: "Shows the sample rows returned by the last Validate & Run on the SQL tab, so you can check that your joins and filters return the rows you expect. If the query returns 0 rows, the joins or filters probably do not match any sample data yet.",
      target: tourSelector(TOUR_TARGETS.sttmSelectTablesDataPreviewPanel),
      placement: "center",
      route: ROUTE,
    },
    {
      id: "sttm-select-tables-data-preview-columns",
      screen: "Screen 4",
      title: "Columns",
      body: "Choose which columns to show. All columns are shown by default, and your choice is kept when you run the query again.",
      target: tourSelector(TOUR_TARGETS.sttmDataPreviewColumns),
      placement: "bottom",
      route: ROUTE,
    },
    {
      id: "sttm-select-tables-data-preview-go-to-sql",
      screen: "Screen 4",
      title: "Go to SQL",
      body: "Shown when there are no results yet or the last run failed. Opens the SQL tab, where Validate & Run fetches the sample rows.",
      target: tourSelector(TOUR_TARGETS.sttmDataPreviewGoToSql),
      placement: "bottom",
      route: ROUTE,
    },
  ],
};
