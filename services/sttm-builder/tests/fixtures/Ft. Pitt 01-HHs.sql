-- Parser-friendly version of "Ft. Pitt 01-HHs.sql"
-- Every join is now a plain equality (col = col, combined with AND only).
-- The OR / TRIM(UPPER()) / LIKE logic was moved into CTEs.
-- Requires the same SET $variables as the original.

WITH JimsHH as (
---------------------------------------------------------------------------------------------------
---- JIM's Code Start------------------------------------------------------------------------------
---------------------------------------------------------------------------------------------------
                select 
                    a.si_portfoliosystemclientid as LegacyPASID,
                    a.accountid as LegacyCRMID,
                    a.si_lastname as lastName,
                    a.si_firstname as firstName,
                    a.si_clientserviceassociate as AccountTeamID,
                    a.si_clientserviceassociate_formattedvalue as AccountTeamName,
                    case 
                        when a.customertypecode_formattedvalue = 'Household' then 'Client Relationship'
                        when a.customertypecode_formattedvalue = 'Institution' then 'Institutional Client'
                        else null
                    end as HouseholdType,
                    case 
                        when a.customertypecode_formattedvalue = 'Household' then 'Wealth Management'
                        when a.customertypecode_formattedvalue = 'Institution' then Null
                        else null
                    end as Category,
                    a.address1_line1,
                    a.address1_line2,
                    a.address1_line3,
                    a.address1_city,
                    a.address1_stateorprovince,
                    a.address1_postalcode,
                    a.address1_country,
                    -- normalized join keys (replace TRIM(UPPER()) inside the ON clauses)
                    TRIM(UPPER(a.address1_country)) as CountryKey,
                    TRIM(UPPER(a.address1_stateorprovince)) as StateKey,
                    case 
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Live Event' then 'Advisor Sourced'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Marketing Campaign' then 'Advisor Sourced'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Personal Networking' then 'Advisor Sourced'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Referral-Client' then 'Client Sourced'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Referral-COI' then 'Solicitor'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Referral-Employee' then 'Non-Advisor (Associate) Sourced'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Referral-Friend' then 'Advisor Sourced'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Referral-SAN' then 'Custodian Referral Network'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Referral-Solicitor' then 'Solicitor'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Referral-TD' then 'Custodian Referral Network'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Referral-WAS' then 'Custodian Referral Network'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Referral-ZOE' then 'Custodian Referral Network'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'Retained Death Assets' then 'Client Sourced'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'RPS Cross-Sell' then 'Advisor Sourced'
                        when a.fp_initialsourceofbusiness_formattedvalue = 'RPS Rollover' then 'Advisor Sourced'
                        else 'Advisor Sourced'
                    end as SourceofBusiness,
                    a.fp_initialsourceofbusiness_formattedvalue as "SoBName",
                    IFNULL(a.fp_initialsourceofbusiness_formattedvalue, '~NONE~') as SoBKey,
                    case when a.fp_initialsourceofbusiness_formattedvalue in ('Referral-SAN','Referral-TD','Referral-WAS')  then 'True' else 'False' end as IsRCPClient,
                    'Electronic' as DeliveryConsent,
                    case
                        when a.fp_consentapproach_formattedvalue = '30 Day Negative Consent' then 'Negative'
                        when a.fp_consentapproach_formattedvalue = '30 Day Positive Consent' then 'Positive'
                        when a.fp_consentapproach_formattedvalue = '60 Day Negative Consent' then 'Negative'
                        else 'Negative'  -- This is the default process
                    end as AgreementConsent,
                    a.name_r as MailMergeFirstLast,
                    a.si_firstname as MailMergeFirstOnly,
                    a.si_startdate as LegacyStartDate,
                    a.si_clientserviceassociate as AccountOwnerID,
                    a.si_clientserviceassociate_formattedvalue as AccountOwnerName,
                    si_lastreviewdate as lastReviewDate,
                    si_nextreviewdate as nextReviewDate,
                    si_reviewfrequency_formattedvalue as ReviewFrequency
                from 
                ACCOUNTS as a
                where (fp_status_formattedvalue = 'Active'
                and statecode_formattedvalue = 'Active'
                and si_relationshipstage_formattedvalue = 'Client'
                )
---------------------------------------------------------------------------------------------------
---- JIM's Code End--------------------------------------------------------------------------------
---------------------------------------------------------------------------------------------------
)

-- Country lookup: one row per match key (alias OR code), replaces the OR join
, CountryLookup as (
    select country_code, TRIM(UPPER(country_alias)) as MatchKey
    from FFP_HDP_CRM_MIG_DB_DEV.SCH_OPS.COUNTRY_CODES
    where country_alias is not null
    union
    select country_code, TRIM(UPPER(country_code)) as MatchKey
    from FFP_HDP_CRM_MIG_DB_DEV.SCH_OPS.COUNTRY_CODES
    where country_code is not null
)

-- State lookup: one row per match key (alias OR code), replaces the OR join
, StateLookup as (
    select state_code, TRIM(UPPER(state_alias)) as MatchKey
    from FFP_HDP_CRM_MIG_DB_DEV.SCH_OPS.STATE_CODES
    where state_alias is not null
    union
    select state_code, TRIM(UPPER(state_code)) as MatchKey
    from FFP_HDP_CRM_MIG_DB_DEV.SCH_OPS.STATE_CODES
    where state_code is not null
)

-- Referral lookup keyed by (REFERRAL_SOURCE__C, SoBKey); same matches as the original nested OR / LIKE join
, ReferralLookup as (
    -- custodian masters tied to a specific SoB name
    select
        mrm.REFERRAL_SOURCE__C,
        case
            when mrm.LEGACY_ID__C like '%TDMaster'       then 'Referral-TD'
            when mrm.LEGACY_ID__C like '%FidelityMaster' then 'Referral-WAS'
            when mrm.LEGACY_ID__C like '%SchwabMaster'   then 'Referral-SAN'
        end as SoBKey,
        mrm.salesforceid
    from FFP_HDP_CRM_MIG_DB_DEV.SCH_DYNAMICS_FTPITT_BBI.MAPPER_REFERRAL_MASTER mrm
    where mrm.LEGACY_ID__C like '%TDMaster'
       or mrm.LEGACY_ID__C like '%FidelityMaster'
       or mrm.LEGACY_ID__C like '%SchwabMaster'

    union

    -- non-CustodianReferralNetwork referrals match any SoB name with the same source
    select
        mrm.REFERRAL_SOURCE__C,
        s.SoBKey,
        mrm.salesforceid
    from FFP_HDP_CRM_MIG_DB_DEV.SCH_DYNAMICS_FTPITT_BBI.MAPPER_REFERRAL_MASTER mrm
    join (select distinct SourceofBusiness, SoBKey from JimsHH) s
        on s.SourceofBusiness = mrm.REFERRAL_SOURCE__C
    where mrm.LEGACY_ID__C not like '%CustodianReferralNetwork%'
)

select  DISTINCT     
    ---  START CORE FIELDS ***************************************************************************
        $TransactionFirmID as "Transaction_Firm__c"
    ,   $ParentOfficeID as "ParentID"
    ,   $LegacyHHcPrefix || JIMSHH.LEGACYCRMID as "Legacy_ID__c"
    ,   $ClientStartDate as "bffs_clientstartdate__c"
    ,   mu.TARGETCRMID as "OwnerId"
    ,   $HHRecordType as "RecordTypeId"
    ,   JIMSHH.HOUSEHOLDTYPE as "Household_Type__c"
    ,   'Current Client' as "FINSERV__STATUS__C"
    ,   $Master_Payout_Date as "Master_Payout_Date__c"
    ,   JIMSHH.CATEGORY "FinServ__ClientCategory__c"
    ,   mhm.legacyhhname as Name
    ,   JIMSHH.ADDRESS1_LINE1
            ||  IFNULL(CHAR(10) || JIMSHH.ADDRESS1_LINE2,'') 
            ||  IFNULL(CHAR(10) || JIMSHH.ADDRESS1_LINE3,'')
        AS "BillingStreet"
    ,   JIMSHH.ADDRESS1_LINE1 as xxAddr1
    ,   JIMSHH.ADDRESS1_LINE2 as xxAddr2
    ,   JIMSHH.ADDRESS1_LINE3 as xxAddr3
    ,   JIMSHH.ADDRESS1_CITY AS "BillingCity"
    ,   sc.state_code AS "BillingState"  
    ,   JIMSHH.ADDRESS1_STATEORPROVINCE as "xxOGStateCode"
    ,   JIMSHH.ADDRESS1_POSTALCODE AS "BillingPostalCode"
    ,   cc.country_code AS "BillingCountry"
    ,   JIMSHH.ADDRESS1_COUNTRY as "xxOGCountryCode"
    ,   mhm.targetcrmhouseholdsourcesystemid as "DoSeparate__FinServ__SourceSystemId__c"
    ,   JIMSHH.LegacyPASID
    ,   CASE JIMSHH.REVIEWFREQUENCY
            WHEN 'Every Other Year' THEN 'Every Two Years'
            WHEN 'Annually'         THEN 'Annually'
            WHEN 'Semi-Annually'    THEN 'Semiannually'
            WHEN 'Quarterly'        THEN 'Quarterly'
    END AS "FinServ__ReviewFrequency__c"
    ,   JIMSHH.LEGACYSTARTDATE as "bffs_legacystartdate__c"
    ,   JIMSHH.LASTREVIEWDATE as "FinServ__LastReview__c" 
    ,   JIMSHH.NEXTREVIEWDATE as "FinServ__NextReview__c" 
    ,   JIMSHH.DeliveryConsent as "Delivery_Consent__c"
    ,   JIMSHH.AGREEMENTCONSENT as "WAA_Consent__c"
    ,   JIMSHH.MAILMERGEFIRSTLAST as "Mail_Merge_First_and_Last__c"
    ,   JIMSHH.MAILMERGEFIRSTONLY as "Mail_Merge_First_Only__c"
    ,   JIMSHH.IsRCPClient as "IS_RCP_Client__c"    
    ---  END CORE FIELDS *****************************************************************************
    ,   rl.salesforceid as "Referral__c"
    ,   JIMSHH.SOURCEOFBUSINESS as "xxSourceForReferral"
    ,   JIMSHH."SoBName"
FROM        JIMSHH
LEFT JOIN   FFP_HDP_CRM_MIG_DB_DEV.SCH_DYNAMICS_FTPITT_BBI.MAPPER_USER mu
        ON  JIMSHH.ACCOUNTOWNERID = mu.DYNAMICS_USER_GUID   
LEFT JOIN   CountryLookup cc
        ON  JIMSHH.CountryKey = cc.MatchKey
LEFT JOIN   StateLookup sc
        ON  JIMSHH.StateKey = sc.MatchKey
LEFT JOIN   FFP_HDP_CRM_MIG_DB_DEV.SCH_DYNAMICS_FTPITT_BBI.MAPPER_HH_MASTER mhm 
        ON  JIMSHH.LegacyPASID = mhm.LEGACYPORTFOLIOACCOUNTID
LEFT JOIN   ReferralLookup rl
        ON  JIMSHH.SOURCEOFBUSINESS = rl.REFERRAL_SOURCE__C
        AND JIMSHH.SoBKey = rl.SoBKey
;
