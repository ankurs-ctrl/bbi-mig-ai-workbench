-- ============================================================
-- DATABASE & SCHEMA
-- ============================================================
CREATE DATABASE IF NOT EXISTS FFP_HDP_CRM_MIG_DB_DEV
  COMMENT = 'AI Assisted Workbench metadata store';

CREATE SCHEMA IF NOT EXISTS FFP_HDP_CRM_MIG_DB_DEV.SCH_STTM_METADATA
  COMMENT = 'Core schema for workbench metadata';
