with otherAddress as (
select a.parentid,
       a.line1,
       a.line2,
       a.line3,
       a.city,
       a.si_stateprovince_formattedvalue,
       a.postalcode,
       a.si_country,
       a.createdon,
       a.ssi_primarymailingaddress_formattedvalue,
from CUSTOMERADDRESSES a
where coalesce(a.ssi_primarymailingaddress_formattedvalue,'Yes') = 'No'
and a.parentid_lookuplogicalname = 'contact'
QUALIFY ROW_NUMBER() OVER (PARTITION BY a.parentid ORDER BY a.createdon) = 1
order by a.parentid
),
employment as (
select e.si_contact,
       e.si_contact_formattedvalue as contactName,
       e.si_company_eh as companyId,
       e.si_company_eh_formattedvalue as companyName,
       e.si_jobtitle,
       c.si_street1,
       c.si_street2,
       c.si_street3,
       c.si_city,
       c.si_stateprovince_formattedvalue,
       c.si_zippostalcode,
       si_country_formattedvalue
from SI_EMPLOYMENTHISTORIES e
left join SI_COMPANIES c on si_companyid = e.si_company_eh
where e.statecode_formattedvalue = 'Active'
QUALIFY ROW_NUMBER() OVER (PARTITION BY e.si_contact ORDER BY e.createdon) = 1
order by e.si_contact
),
conns as (
select 
    record1id as contactID,
    record1id_formattedvalue as contactName,
    record1roleid_formattedvalue as role,
    record2id as HHID,
    record2id_formattedvalue as HHName
from CONNECTIONS
where record1objecttypecode_formattedvalue = 'Contact'
and record2objecttypecode_formattedvalue = 'Household'
and record1roleid is not null
)

, JimsContacts as (
    select distinct 
        c.contactid as LegacyCRMID,
        Case
            when c.customertypecode_formattedvalue in ('Client', 'Former Client', 'Former Prospect', 'FPCGX Holder','Prospect', 'RPS Participant') then 'Person'
            when c.customertypecode_formattedvalue = 'Entity Contact' then 'Entity'
            when c.CUSTOMERTYPECODE_FORMATTEDVALUE = 'Non-Client' and e.companyname is not null and cn.contactid is null and c.parentcustomerid is null then 'Business'
            else 'Person'
        End as ContactType,
        c.customertypecode_formattedvalue,
    
         Case 
            when a.fp_status_formattedvalue = 'Active' and a.statecode_formattedvalue = 'Active'and a.si_relationshipstage_formattedvalue = 'Client' then c.parentcustomerid
            else null
        end as PrimaryHouseholdID,
        Case 
            when a.fp_status_formattedvalue = 'Active' and a.statecode_formattedvalue = 'Active'and a.si_relationshipstage_formattedvalue = 'Client' then c.parentcustomerid_formattedvalue 
            else null
        end
        as PrimaryHouseholdName,
        c.salutation,
        c.firstname,
        c.middlename,
        c.lastname,
        c.suffix,
        c.birthdate,
        c.si_ssnsin,
        c.mobilephone as mobile,
        c.telephone2 as homephone,
        c.telephone1 as BusinessPhone,
        c.emailaddress1 as Email,
        case
            when c.emailaddress2 is not null and c.emailaddress3 is not null then 
                c.emailaddress2 ||','||c.emailaddress3
            when c.emailaddress2 is not null then 
                c.emailaddress2
            else
                c.emailaddress3
        end as AdditionalEmailAddresses,
        c.address1_line1,
        c.address1_line2,
        c.address1_line3,
        c.address1_city,
        c.address1_stateorprovince,
        c.address1_postalcode,
        c.address1_country,
        oa.line1 as otheraddress_line1,
        oa.line2 as otheraddress_line2,
        oa.line3 as otheraddress_line3,
        oa.city as otheraddress_city,
        oa.si_stateprovince_formattedvalue as otheraddress_stateprovince,
        oa.postalcode as otheraddress_postalcode,
        oa.si_country as otheraddress_country,
        e.companyname as CurrentEmployer,
        e.si_street1 as company_street1,
        e.si_street2 as company_street2,
        e.si_street3 as company_street3,
        e.si_city as company_city,
        e.si_stateprovince_formattedvalue as company_state,
        e.si_zippostalcode as company_zip,
        e.si_country_formattedvalue as company_country,
        c.si_occupation,
        e.si_jobtitle,
        c.gendercode_formattedvalue,
        case 
            when c.familystatuscode_formattedvalue = 'Other' then 'Unspecified'
            when c.familystatuscode_formattedvalue = 'Domestic Partner' then 'Domestic Partnership'
            when c.familystatuscode_formattedvalue = 'Single' then 'Single'
            when c.familystatuscode_formattedvalue = 'Married' then 'Married'
            when c.familystatuscode_formattedvalue = 'Divorced' then 'Divorced'
            when c.familystatuscode_formattedvalue = 'Widowed' then 'Widowed'
            else null
        end as MaritalStatus,
        c.si_deceased,
        c.si_dateofdeath,
    
        Case
            when c.CUSTOMERTYPECODE_FORMATTEDVALUE = 'Non-Client' and e.companyname is not null and cn.contactid is null and c.parentcustomerid is null then e.companyId
            else null
        End as BizAccountID,
        Case
            when c.CUSTOMERTYPECODE_FORMATTEDVALUE = 'Non-Client' and e.companyname is not null and cn.contactid is null and c.parentcustomerid is null then e.companyName
            else null
        End as BizAccountName,
        c.fax,
        case 
            when a.fp_status_formattedvalue = 'Active' and a.statecode_formattedvalue = 'Active'and a.si_relationshipstage_formattedvalue = 'Client' and c.contactid = a.primarycontactid then 'Yes'
            else 'No'
        end as HeadOfHousehold,
        c.owninguser
        
    from CONTACTS c
    left join otherAddress oa on oa.parentid = c.contactid
    left join employment e on e.si_contact = c.contactid
    left join conns cn on cn.contactid = c.contactid
    left join ACCOUNTS a on a.accountid = c.parentcustomerid
    where c.statecode_formattedvalue = 'Active'
)

SELECT  DISTINCT
        'Import as Contact - Record Type is tied to Contact' as "Import Notes"
        ,   $LegacyContactPrefix || JimsContacts.LegacyCRMID as "Legacy_Id__c"
        ,   JimsContacts.CONTACTTYPE AS "bffs_contacttype__c"
        ,   CASE JimsContacts.CONTACTTYPE
                WHEN 'Business' THEN $BizContactRecordType
                ELSE $IndvContactRecordType
            END AS "RecordTypeID"
        ,   CASE 
                WHEN JimsContacts.CONTACTTYPE = 'Business' THEN 'Associated Contact'
                WHEN JimsContacts.CUSTOMERTYPECODE_FORMATTEDVALUE in ('Non-Client') THEN 'Associated Contact'
                WHEN JimsContacts.CUSTOMERTYPECODE_FORMATTEDVALUE in ('Former Client','Former Prospect') THEN JimsContacts.CUSTOMERTYPECODE_FORMATTEDVALUE
                WHEN JimsContacts.CUSTOMERTYPECODE_FORMATTEDVALUE in ('RPS Participant','Prospect') THEN 'Prospect'
                WHEN JimsContacts.CUSTOMERTYPECODE_FORMATTEDVALUE in ('Client') THEN 'Current Client'
                WHEN JimsContacts.CUSTOMERTYPECODE_FORMATTEDVALUE in ('Entity Contact') THEN 'Prospect'
                WHEN JimsContacts.PrimaryHouseholdID IS NOT NULL THEN 'Current Client'
                ELSE 'Associated Contact'  
            END AS "IndvAccount.FinServ__Status__c"

        ,   JimsContacts.Salutation as "Salutation"
        ,   JimsContacts.FirstName as "FirstName"
        ,   JimsContacts.MiddleName as "MiddleName"
        ,   JimsContacts.LastName as "LastName"
        ,   JimsContacts.Suffix as "Suffix"
        ,   JimsContacts.BirthDate as "Birthdate"
        ,   JimsContacts.SI_SSNSIN as "SSN__c"
        ,   JimsContacts.MOBILE as "MobilePhone"
        ,   JimsContacts.HOMEPHONE as "HomePhone"
        ,   JimsContacts.BUSINESSPHONE as "BusinessPhone__c"
        ,   CASE 
                WHEN JimsContacts.MOBILE is not null then 'Mobile'
                WHEN JimsContacts.HOMEPHONE is not null then 'Home'
                WHEN JimsContacts.BUSINESSPHONE is not null then 'Business'
                ELSE ''
            END as "Primary_Phone_Type__c"
        ,   JimsContacts.Fax as Fax
        ,   JimsContacts.EMAIL as "Email"
        ,   JimsContacts.ADDITIONALEMAILADDRESSES as "Additional_Email_Addresses__c"
        ,   JimsContacts.ADDRESS1_LINE1
                ||  IFNULL(CHAR(10) || JimsContacts.ADDRESS1_LINE2,'') 
                ||  IFNULL(CHAR(10) || JimsContacts.ADDRESS1_LINE3,'')
            AS "MailingStreet"
        ,   JimsContacts.ADDRESS1_CITY as "MailingCity"
        ,   JimsContacts.ADDRESS1_STATEORPROVINCE as "XXogMailingState"
        ,   scMail.State_Code as "MailingState"
        ,   JimsContacts.ADDRESS1_POSTALCODE as "MailingPostalCode"
        ,   JimsContacts.ADDRESS1_COUNTRY as "XXogMailingCountry"
        ,   ccMail.COUNTRY_CODE as "MailingCountry"
        ,   JimsContacts.OTHERADDRESS_LINE1
                ||  IFNULL(CHAR(10) || JimsContacts.OTHERADDRESS_LINE2,'') 
                ||  IFNULL(CHAR(10) || JimsContacts.OTHERADDRESS_LINE3,'')
            AS "OtherStreet"
        ,   JimsContacts.OTHERADDRESS_CITY as "OtherCity"
        ,   JimsContacts.OTHERADDRESS_STATEPROVINCE as "XXogOtherState"
        ,   scOther.State_Code as "OtherState"
        ,   JimsContacts.OTHERADDRESS_POSTALCODE as "OtherPostalCode"
        ,   JimsContacts.OTHERADDRESS_COUNTRY as "XXogOtherCountry"
        ,   ccOther.COUNTRY_CODE as "OtherCountry"
        ,   null as "Pronouns"
        ,   JimsContacts.gendercode_formattedvalue as "FinServ__Gender__c"
        ,   JimsContacts.MARITALSTATUS as "FinServ__MaritalStatus__c"
        ,   null as "FinServ__WeddingAnniversary__c"
        ,   iff(JimsContacts.si_dateofdeath is not null,'True','False') as "bffs_deceased__c"
        ,   JimsContacts.si_dateofdeath as "bffs_deceaseddate__c"
        ,   null as "bffs_designation__c"
        ,   JimsContacts.SI_OCCUPATION as "FinServ__Occupation__c"
        ,   JimsContacts.SI_JOBTITLE as "Title"
        ,   JimsContacts.CurrentEmployer as "FinServ__CurrentEmployer__c"
        ,   '*****************************' as "xxxIndv_ACCOUNT_FIELDS"
        ,   $LegacyContactPrefix || JimsContacts.LegacyCRMID as "xxxIndv_ACCOUNT_Legacy_Id__c"
        ,   CASE HEADOFHOUSEHOLD
                WHEN 'No' THEN NULL
                WHEN 'Yes' THEN mhm.targetcrmcontactsourcesystemid
                ELSE NULL
            END as "xxxIndv_ACCOUNT_FinServ__SourceSystemID__c"
        ,   CASE  
                WHEN mba.legacy_id__c IS null THEN 'AccountId to right NOT populated:' 
                ELSE mba.targetcrmid
            END AS "xxxBizContactAcctIdOnly"
        ,   mba.targetcrmid as AccountId
        ,   IFNULL(mu.targetcrmid , $BackupOwnerID) as "OwnerId"
        
FROM        JimsContacts
LEFT JOIN FFP_HDP_CRM_MIG_DB_UAT.SCH_OPS.COUNTRY_CODES ccMail
    ON  TRIM(UPPER(ccMail.COUNTRY_ALIAS)) = TRIM(UPPER(JimsContacts.ADDRESS1_COUNTRY))
    OR  TRIM(UPPER(ccMail.country_code)) = TRIM(UPPER(JimsContacts.ADDRESS1_COUNTRY))
LEFT JOIN FFP_HDP_CRM_MIG_DB_UAT.SCH_OPS.STATE_CODES scMail
    ON TRIM(UPPER(JimsContacts.ADDRESS1_STATEORPROVINCE)) = TRIM(UPPER(scMail.STATE_ALIAS))
    OR TRIM(UPPER(JimsContacts.ADDRESS1_STATEORPROVINCE)) = TRIM(UPPER(scMail.STATE_CODE))
LEFT JOIN FFP_HDP_CRM_MIG_DB_UAT.SCH_OPS.COUNTRY_CODES ccOther
    ON  TRIM(UPPER(ccOther.COUNTRY_ALIAS)) = TRIM(UPPER(JimsContacts.ADDRESS1_COUNTRY))
    OR  TRIM(UPPER(ccOther.country_code)) = TRIM(UPPER(JimsContacts.ADDRESS1_COUNTRY))
LEFT JOIN FFP_HDP_CRM_MIG_DB_UAT.SCH_OPS.STATE_CODES scOther
    ON TRIM(UPPER(JimsContacts.OTHERADDRESS_STATEPROVINCE)) = TRIM(UPPER(scOther.STATE_ALIAS))
    OR TRIM(UPPER(JimsContacts.OTHERADDRESS_STATEPROVINCE)) = TRIM(UPPER(scOther.STATE_CODE))
LEFT JOIN FFP_HDP_CRM_MIG_DB_UAT.SCH_DYNAMICS_FTPITT_BBI.Mapper_Biz_Account mba
    ON $LegacyHHcPrefix || JimsContacts.BizAccountID = mba.Legacy_Id__c
LEFT JOIN FFP_HDP_CRM_MIG_DB_UAT.SCH_DYNAMICS_FTPITT_BBI.MAPPER_HH_MASTER mhm 
        on JimsContacts.PrimaryHouseholdID  = mhm.LEGACYCRMID    
LEFT JOIN   FFP_HDP_CRM_MIG_DB_UAT.SCH_DYNAMICS_FtPitt_BBI.MAPPER_USER mu
    on   JimsContacts.owninguser = mu.DYNAMICS_USER_GUID
;