-- Anonymized reduction of a Dynamics CRM household upload (Kovitz-shaped).
-- Same constructs as the client script: SET variables, IDENTIFIER($...) master
-- CTEs, a nested SOURCE CTE, OR/concatenation join predicates and a trailing
-- commented-out WHERE. No client identifiers, record IDs or firm names.
Set MigrationDataSchema = 'SCH_DYNAMICS_SAMPLE_DATA';
Set MigrationMASterSchema = 'SCH_DYNAMICS_SAMPLE_MASTER';
SET LegacyHHcPrefix = 'SMPL_DYN_';
SET TransactionFirmID = 'FIRM_PLACEHOLDER';
SET CoreMigrationDatabase = 'SAMPLE_MIG_DB';
SET HHRecordType = 'RECORD_TYPE_PLACEHOLDER';

USE DATABASE IDENTIFIER($CoreMigrationDatabase);
USE SCHEMA   IDENTIFIER($MigrationDataSchema);

SET UserMASterTable = CONCAT($MigrationMASterSchema , '.MAPPER_USER');
SET HHMASterTable = CONCAT($MigrationMASterSchema , '.MAPPER_HH_MASTER');
SET ReferralMASterTable = CONCAT($MigrationMASterSchema , '.MAPPER_REFERRAL_MASTER');

WITH   USER_MASTER AS (
    SELECT  *
    FROM    IDENTIFIER($UserMasterTable)
)

,   HOUSEHOLD_MASTER AS (
        SELECT  *
        FROM IDENTIFIER($HHMasterTable)
)

,   REFERRAL_MASTER AS (
        SELECT  *
        FROM IDENTIFIER($ReferralMasterTable)
)

,   SOURCE AS (
with
PrimaryContact as (
select a.accountid,
       c.contactid,
       c.fullname
from contacts c
join accounts a on a.accountid = c.PARENTCUSTOMERID
where a.primarycontactid = c.contactid
)
select
   distinct
   a.accountid as legacyCRMID,
   a.name,
   a.ownerid as Owner,
   a.address1_country as shippingcountry,
   a.sourceofbusiness as SourceOfBusiness,
   pc.fullname as PrimaryContactName
from accounts a
left join PrimaryContact pc on pc.accountid = a.accountid
where a.statecode = 0
)

SELECT  DISTINCT
        $TransactionFirmID AS "Transaction_Firm__c"
    ,   $LegacyHHcPrefix || SOURCE.LEGACYCRMID AS "Legacy_ID__c"
    ,   $HHRecordType AS "RecordTypeId"
    ,   'Current Client' AS "FINSERV__STATUS__C"
    ,   LEFT(COALESCE(mhm.LEGACY_HOUSEHOLD_NAME, SOURCE.name),100) AS Name -- LASTNAME || ', ' || FIRSTNAME
    ,   cc.country_code AS "ShippingCountryCode"
    ,   mhm.TARGET_CRM_HOUSEHOLD_SOURCE_SYSTEM_ID AS "DoSeparate__FinServ__SourceSystemId__c"
    ,   mrm.SALESFORCE_ID AS "Referral__c"
    ,   Source.SourceOfBusiness AS "xxSourceForReferral"
    ,   mu.TARGET_CRM_ID AS "OwnerId"
FROM SOURCE
LEFT JOIN USER_MASTER mu
    ON   SOURCE.Owner = mu.SOURCE_CRM_ID
LEFT JOIN SAMPLE_MIG_DB.SCH_OPS.COUNTRY_CODES cc
    ON  TRIM(UPPER(cc.COUNTRY_ALIAS)) = TRIM(UPPER(SOURCE.shippingcountry))
    OR  TRIM(UPPER(cc.country_code)) = TRIM(UPPER(SOURCE.shippingcountry))
LEFT JOIN HOUSEHOLD_MASTER mhm
    ON $LegacyHHcPrefix || SOURCE.LegacyCRMID = mhm.TARGET_CRM_LEGACY_ID
LEFT JOIN REFERRAL_MASTER mrm
    ON  SOURCE.SOURCEOFBUSINESS = mrm.REFERRAL_SOURCE__C
    AND mrm.LEGACY_ID__C NOT LIKE '%CustodianReferralNetwork%'
-- WHERE (
--     "DoSeparate__FinServ__SourceSystemId__c" IS NOT NULL
-- )
