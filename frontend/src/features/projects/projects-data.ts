export type ProjectMappingStatus = "complete" | "partial" | "draft";

export type ProjectPerson = {
  initials: string;
  name: string;
  timestamp: string;
  /** "9d ago"; absent for people made locally before the server answers. */
  ago?: string;
};

export type ProjectItem = {
  id: string;
  name: string;
  description: string;
  themeColor: string;
  themeBg: string;
  themeBorder: string;
  coveragePercent: number;
  coverageBarColor: string;
  totalMappings: number;
  completeCount: number;
  partialCount: number;
  draftCount: number;
  /** Active firm values in the project (from the projects summary). */
  firmValueCount: number;
  /** Distinct SQL files uploaded to the project (from the projects summary). */
  sqlUploadCount: number;
  createdBy: ProjectPerson;
  lastModifiedBy: ProjectPerson;
  domain?: string;
  intendedOutcome?: string;
  businessProcess?: string;
  owner?: string;
  linkedProjectIds?: string[];
  projectTemplateId?: string;
  sourceSystemKey?: string;
  bootstrapMode?: "AUTO" | "EMPTY";
  bootstrapIdempotencyKey?: string;
  selectedTargetTables?: string[];
};
