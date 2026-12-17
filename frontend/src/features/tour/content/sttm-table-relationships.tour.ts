import type { TourDefinition } from "../types/tour.types";
import { TOUR_TARGETS, tourSelector } from "../constants/tour-targets";

const ROUTE = "/sttm/builder/new";

export const sttmTableRelationshipsTour: TourDefinition = {
  id: "sttm-table-relationships",
  label: "STTM — Select Tables · Table Relationships",
  description: "The selected tables and their joins drawn as a canvas.",
  routes: [ROUTE],
  steps: [
    {
      id: "sttm-table-relationships-canvas",
      screen: "Screen 4",
      title: "Table Relationships",
      body: "Each card is a selected source table or CTE; the Driving table is tagged. Lines between cards are the joins. Click a card to see its columns, click a line to edit that join, or drag from one column's handle to another column to create a new join. Cards can be dragged to rearrange the layout.",
      target: tourSelector(TOUR_TARGETS.sttmTableRelationshipsPanel),
      placement: "center",
      route: ROUTE,
    },
    {
      id: "sttm-table-relationships-legend",
      screen: "Screen 4",
      title: "Legend",
      body: "Line colours show the join type (INNER, LEFT, RIGHT, FULL). A dashed line means two tables are not joined yet; add the join in Join Definitions on the Select Tables tab, or connect column handles here. The key icons mark primary and foreign key columns.",
      target: tourSelector(TOUR_TARGETS.sttmRelationshipsLegend),
      placement: "top",
      route: ROUTE,
    },
  ],
};
