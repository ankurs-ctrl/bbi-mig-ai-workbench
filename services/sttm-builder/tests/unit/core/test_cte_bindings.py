import pytest

from app.core.cte_bindings import direct_output_bindings


@pytest.mark.parametrize('sql,outputs,expected', [
    ('WITH original AS (SELECT a.ID AS LegacyCRMID FROM D.S.A a WHERE a.ACTIVE=TRUE) SELECT * FROM original',
     ['LegacyCRMID'], {('D','S','A','ID'): ['LegacyCRMID']}),
    ('SELECT a.ID AS "SoBName" FROM D.S.A a', ['SoBName'], {('D','S','A','ID'): ['"SoBName"']}),
    ('SELECT a.ID AS ID, UPPER(a.NAME) AS NAME FROM D.S.A a', ['ID','NAME'], {('D','S','A','ID'): ['ID']}),
    ('SELECT ID FROM D.S.A a JOIN D.S.B b ON a.ID=b.ID', ['ID'], {}),
    ('WITH x(other) AS (SELECT ID FROM D.S.A) SELECT other FROM x', ['other'], {}),
    ('SELECT a.* EXCLUDE ID FROM D.S.A a', ['ID'], {}),
    ('SELECT ID FROM D.S.A UNION ALL SELECT ID FROM D.S.B', ['ID'], {}),
    ('SELECT a.ID FROM D.S.A "a"', ['ID'], {}),
    ('SELECT "a"."Id" FROM D.S.A "a"', ['Id'], {('D','S','A','Id'): ['"Id"']}),
    ('SELECT a.ID AS ID, a.OTHER AS ID FROM D.S.A a', ['ID'], {}),
    ('SELECT b.ID FROM D.S.A a LEFT JOIN D.S.B b ON a.ID=b.ID', ['ID'], {}),
    ('SELECT a.ID FROM D.S.A a RIGHT JOIN D.S.B b ON a.ID=b.ID', ['ID'], {}),
    ('SELECT a.ID FROM D.S.A a GROUP BY ROLLUP(a.ID)', ['ID'], {}),
    ('WITH x AS (SELECT ID FROM D.S.A) SELECT a.ID FROM x a LEFT JOIN x b ON a.ID=b.ID', ['ID'], {}),
    ('SELECT a.ID FROM D.S.A a LEFT JOIN D.S.B b ON a.ID=b.ID', ['ID'], {('D','S','A','ID'): ['ID']}),
])
def test_direct_output_lineage_is_conservative(sql, outputs, expected):
    assert direct_output_bindings(sql, [{'name': name} for name in outputs]) == expected


def _request(column='ID', expression=None):
    from app.schema.mapping_sql import MappingSqlCompileRequest
    return MappingSqlCompileRequest.model_validate({
        'driving_relation_id':'driver', 'validate_with_explain':False,
        'relation_graph': {'nodes': [
            {'relation_id':'D.S.A','alias':'accounts','kind':'PHYSICAL_TABLE',
             'table':{'database':'D','schema':'S','table':'A'}},
            {'relation_id':'driver','alias':'cte_jimshh','kind':'DERIVED_SOURCE',
             'sql_text':'WITH jimshh AS (SELECT a.ID AS LegacyCRMID, UPPER(a.NAME) AS CleanName FROM D.S.A a WHERE a.ACTIVE = TRUE) SELECT * FROM jimshh',
             'output_columns':[{'name':'LegacyCRMID'},{'name':'CleanName'}]},
        ]},
        'mappings':[{'target_column':'TARGET_ID','source_columns':[f'D.S.A.{column}'],
                     'source_dependencies':[f'D.S.A.{column}'],'rule':'Direct','expression':expression}],
    })


def test_partial_draft_does_not_allow_full_compiler_to_skip_invalid_row():
    from app.core.mapping_sql import MappingSqlService
    from app.schema.mapping_sql import MappingSqlMappingItem
    request = _request()
    request.mappings = [MappingSqlMappingItem(target_column=target, rule='Direct',
        source_columns=['cte_jimshh.LegacyCRMID'],
        source_dependencies=['cte_jimshh.LegacyCRMID'])
        for target in ['LEGACY_ID__C', 'NAME', 'MAIL_MERGE_FIRST_AND_LAST__C', 'PARENTID']]
    service = MappingSqlService(session=None, analyst_client=None)
    result = service.compile(request)
    assert 'AS PARENTID' in result.canonical_preview_sql
    request.mappings.append(MappingSqlMappingItem(target_column='TRANSACTION_FIRM__C',
        rule='Direct', source_columns=['D.S.A.ACCOUNTNUMBER'], source_dependencies=['D.S.A.ACCOUNTNUMBER']))
    before = request.model_dump()
    with pytest.raises(ValueError, match='(?i)disconnect'):
        service.compile(request)
    assert request.model_dump() == before
    assert len(request.mappings) == 5


def test_compile_adapts_passthrough_without_mutating_authored_mapping():
    from app.core.mapping_sql import MappingSqlService
    request = _request(expression="'accounts.ID' || accounts.ID")
    before = request.model_dump()
    result = MappingSqlService(session=None, analyst_client=None).compile(request)
    assert request.model_dump() == before
    assert result.required_relation_ids == ['driver']
    assert "'accounts.ID' || cte_jimshh.LegacyCRMID" in result.canonical_preview_sql
    assert 'a.ACTIVE = TRUE' in result.preview_sql
    assert any('authored rule unchanged' in note for note in result.warnings)


def test_five_outer_joins_and_37_rows_preserve_population_across_aliases():
    from app.core.mapping_sql import MappingSqlService
    from app.schema.mapping_sql import MappingSqlMappingItem
    from app.schema.sttm_builder import RelationNode, RelationEdge
    from app.schema.common import TableRef
    for alias in ['cte_jimshh', 'household_source']:
        request = _request()
        request.relation_graph.nodes[1].alias = alias
        request.mappings = [MappingSqlMappingItem(target_column=f'TARGET_{index}',
            expression="'FPT_DYN_' || accounts.ID", source_columns=['D.S.A.ID'],
            source_dependencies=['D.S.A.ID']) for index in range(37)]
        for index in range(5):
            relation = f'D.L.LOOKUP_{index}'
            request.relation_graph.nodes.append(RelationNode(relation_id=relation,
                kind='PHYSICAL_TABLE', alias=f'lookup_{index}',
                table=TableRef(database='D',schema='L',table=f'LOOKUP_{index}')))
            request.relation_graph.edges.append(RelationEdge(edge_id=f'join-{index}',
                left_relation_id='driver',right_relation_id=relation,join_type='LEFT',
                additional_predicate=f'{alias}.LegacyCRMID = lookup_{index}.ID OR lookup_{index}.ID IS NULL'))
        before = request.model_dump()
        result = MappingSqlService(session=None, analyst_client=None).compile(request)
        assert request.model_dump() == before
        assert len(result.required_relation_ids) == 6
        assert 'D.S.A' not in result.required_relation_ids
        assert result.canonical_preview_sql.count('LEFT JOIN') == 5
        assert result.canonical_preview_sql.count(' OR ') == 5
        assert result.canonical_preview_sql.count(' AS TARGET_') == 37
        assert 'a.ACTIVE = TRUE' in result.preview_sql
        assert f"'FPT_DYN_' || {alias}.LegacyCRMID" in result.canonical_preview_sql


def test_fresh_automap_rejects_parent_reference_even_when_legacy_compile_can_adapt():
    from app.core.sttm_builder import STTMBuilderService
    request = _request()
    assert STTMBuilderService._outer_source_binding_error(request.relation_graph, 'driver', ['D.S.A.ID'])
    assert STTMBuilderService._outer_source_binding_error(request.relation_graph, 'driver', ["TRIM(accounts.ID)"])
    assert STTMBuilderService._outer_source_binding_error(request.relation_graph, 'driver', ['cte_jimshh.LegacyCRMID']) is None


def test_full_predicate_edges_are_connected_for_automap_preparation():
    from app.core.automap_policy import source_preparation_issues
    context = {'workspace_context':{'driving_relation_id':'driver'}, 'relation_graph':{
        'nodes':[{'relation_id':'driver'},{'relation_id':'lookup'}],
        'edges':[{'left_relation_id':'driver','right_relation_id':'lookup',
                  'conditions':[], 'additional_predicate':'driver.ID=lookup.ID OR lookup.ID IS NULL'}]}}
    assert source_preparation_issues(context) == []


@pytest.mark.parametrize('valid_repair', [True, False])
def test_fresh_mapping_retry_keeps_only_outer_binding(valid_repair):
    import asyncio
    from app.core.sttm_builder import STTMBuilderService
    from app.schema.sttm_builder import STTMBuilderEnvelopeRequest, STTMBuilderResponse, SourceMappingResult
    request = STTMBuilderEnvelopeRequest.model_validate({'operation':'sttm.auto_map',
        'context':{'relation_graph':_request().relation_graph.model_dump(),
                   'workspace_context':{'page':'mapping','driving_relation_id':'driver'}},
        'data':{'intent':'AUTO_MAP','attributes':[{'target_attribute':'TARGET_ID',
                  'target_table':{'database':'D','schema':'T','table':'TARGET'}}]}})
    def response(source):
        return STTMBuilderResponse.from_invocation(request,thread_id='fixture',parent_message_id=None,
            agent='SOURCE_MAPPING_AGENT',message='',status='completed',
            result=SourceMappingResult.model_validate({'mappings':{'TARGET_ID':{
                'source_attributes':[source],'source_dependencies':[source],'confidence_score':.9,
                'preprocessing_rule_type':'Direct','used_learning_ids':['original-proof']}}}))
    service = object.__new__(STTMBuilderService)
    service.invoke = lambda *args, **kwargs: response('cte_jimshh.LegacyCRMID' if valid_repair else 'accounts.ID')
    original = response('accounts.ID')
    result = asyncio.run(service._repair_direct_source_bindings(request,original,governance_decision=None))
    mapping = result.result.mappings['TARGET_ID']
    assert original.result.mappings['TARGET_ID'].source_attributes == ['accounts.ID']
    assert mapping.used_learning_ids == ['original-proof']
    if valid_repair:
        assert mapping.source_attributes == ['cte_jimshh.LegacyCRMID']
    else:
        assert mapping.transformation_classification == 'unresolved'


def _mapping_701_fixture():
    from app.core.mapping_sql import MappingSqlService
    from app.schema.mapping_sql import MappingSqlMappingItem
    from app.schema.sttm_builder import RelationNode, RelationEdge
    from app.schema.common import TableRef
    request = _request()
    source = '''WITH jimshh AS (SELECT a.ACCOUNTID AS LegacyCRMID,
      a.SI_PORTFOLIOSYSTEMCLIENTID AS LegacyPASID, a.NAME_R AS MailMergeFirstLast,
      a.SI_FIRSTNAME, a.SI_FIRSTNAME AS MailMergeFirstOnly,
      a.SI_CLIENTSERVICEASSOCIATE AS AccountOwnerID,
      a.ADDRESS1_LINE1, a.ADDRESS1_LINE2, a.ADDRESS1_LINE3, a.ADDRESS1_CITY,
      a.ADDRESS1_STATEORPROVINCE, a.ADDRESS1_POSTALCODE, a.ADDRESS1_COUNTRY,
      a.SI_STARTDATE AS LegacyStartDate, a.SI_LASTREVIEWDATE AS LastReviewDate,
      a.SI_NEXTREVIEWDATE AS NextReviewDate, a.SI_REVIEWFREQUENCY_FORMATTEDVALUE AS ReviewFrequency,
      CASE WHEN a.CUSTOMERTYPECODE_FORMATTEDVALUE='Household' THEN 'Client Relationship'
        WHEN a.CUSTOMERTYPECODE_FORMATTEDVALUE='Institution' THEN 'Institutional Client' ELSE NULL END AS HouseholdType,
      CASE WHEN a.CUSTOMERTYPECODE_FORMATTEDVALUE='Household' THEN 'Wealth Management' ELSE NULL END AS Category,
      CASE WHEN a.FP_INITIALSOURCEOFBUSINESS_FORMATTEDVALUE IN ('Referral-SAN','Referral-TD','Referral-WAS')
        THEN 'Custodian Referral Network' ELSE 'Advisor Sourced' END AS SourceOfBusiness,
      a.FP_INITIALSOURCEOFBUSINESS_FORMATTEDVALUE AS "SoBName",
      CASE WHEN a.FP_INITIALSOURCEOFBUSINESS_FORMATTEDVALUE IN ('Referral-SAN','Referral-TD','Referral-WAS') THEN 'True' ELSE 'False' END AS IsRCPClient,
      'Electronic' AS DeliveryConsent,
      CASE WHEN a.FP_CONSENTAPPROACH_FORMATTEDVALUE='30 Day Positive Consent' THEN 'Positive' ELSE 'Negative' END AS AgreementConsent
      FROM D.S.A a WHERE a.FP_STATUS_FORMATTEDVALUE='Active' AND a.STATECODE_FORMATTEDVALUE='Active'
      AND a.SI_RELATIONSHIPSTAGE_FORMATTEDVALUE='Client') SELECT * FROM jimshh'''
    from sqlglot import parse_one, exp
    names = [item.alias_or_name for item in next(parse_one(source).find_all(exp.CTE)).this.expressions]
    driver = request.relation_graph.nodes[1]
    driver.sql_text = source
    for name in ['cte_jimshh', 'cte_cte_jimshh', 'cte_cte_cte_jimshh']:
        driver.sql_text = f'WITH {name} AS ({driver.sql_text}) SELECT * FROM {name}'
    driver.output_columns = [{'name':name} for name in names]
    predicates = [
      'cte_jimshh.AccountOwnerID = users.DYNAMICS_USER_GUID',
      'cte_jimshh.LegacyPASID = households.LEGACYPORTFOLIOACCOUNTID',
      'TRIM(UPPER(countries.COUNTRY_ALIAS)) = TRIM(UPPER(cte_jimshh.ADDRESS1_COUNTRY)) OR TRIM(UPPER(countries.COUNTRY_CODE)) = TRIM(UPPER(cte_jimshh.ADDRESS1_COUNTRY))',
      'TRIM(UPPER(cte_jimshh.ADDRESS1_STATEORPROVINCE)) = TRIM(UPPER(states.STATE_ALIAS)) OR TRIM(UPPER(cte_jimshh.ADDRESS1_STATEORPROVINCE)) = TRIM(UPPER(states.STATE_CODE))',
      '''cte_jimshh.SourceOfBusiness = referrals.REFERRAL_SOURCE__C AND ((cte_jimshh."SoBName" = 'Referral-TD' AND referrals.LEGACY_ID__C LIKE '%TDMaster') OR (cte_jimshh."SoBName" = 'Referral-WAS' AND referrals.LEGACY_ID__C LIKE '%FidelityMaster') OR (cte_jimshh."SoBName" = 'Referral-SAN' AND referrals.LEGACY_ID__C LIKE '%SchwabMaster') OR NOT referrals.LEGACY_ID__C LIKE '%CustodianReferralNetwork%')''',
    ]
    for alias,predicate in zip(['users','households','countries','states','referrals'],predicates):
        relation = f'D.L.{alias.upper()}'
        request.relation_graph.nodes.append(RelationNode(relation_id=relation,kind='PHYSICAL_TABLE',alias=alias,
            table=TableRef(database='D',schema='L',table=alias.upper())))
        request.relation_graph.edges.append(RelationEdge(edge_id=alias,left_relation_id='driver',
            right_relation_id=relation,join_type='LEFT',additional_predicate=predicate))
    return request, predicates


def test_701_business_shape_keeps_current_five_predicates_and_flags_transforms():
    from app.core.mapping_sql import MappingSqlService
    from app.schema.mapping_sql import MappingSqlMappingItem
    from sqlglot import parse_one
    request, predicates = _mapping_701_fixture()
    request.mappings = [MappingSqlMappingItem(target_column='LEGACY_ID__C',expression="'FPT_DYN_' || accounts.ACCOUNTID",
        source_columns=['D.S.A.ACCOUNTID'])]
    result = MappingSqlService(session=None,analyst_client=None).compile(request)
    assert result.canonical_preview_sql.count('LEFT JOIN') == 5
    for predicate in predicates:
        assert parse_one(predicate,read='snowflake').sql(dialect='snowflake') in result.canonical_preview_sql
    assert all(term in result.preview_sql for term in ['FP_STATUS_FORMATTEDVALUE', 'STATECODE_FORMATTEDVALUE', 'SI_RELATIONSHIPSTAGE_FORMATTEDVALUE'])
    request.mappings = [MappingSqlMappingItem(target_column='WAA_CONSENT__C',source_columns=['D.S.A.FP_CONSENTAPPROACH_FORMATTEDVALUE'])]
    with pytest.raises(ValueError,match='Affected targets: WAA_CONSENT__C'):
        MappingSqlService(session=None,analyst_client=None).compile(request)


def test_701_all_37_authored_rows_are_preserved_in_binding_review():
    from app.core.mapping_sql import MappingSqlService
    from app.schema.mapping_sql import MappingSqlMappingItem
    request, _ = _mapping_701_fixture()
    # Sanitized constants/identities; binding choices and rule shapes match snapshot 701.
    direct = {
        'OWNERID':'users.TARGETCRMID', 'FINSERV__CLIENTCATEGORY__C':'accounts.CUSTOMERTYPECODE_FORMATTEDVALUE',
        'NAME':'households.LEGACYHHNAME', 'BILLINGSTREET':'accounts.ADDRESS1_LINE1',
        'ADDR1':'accounts.ADDRESS1_LINE1', 'ADDR2':'accounts.ADDRESS1_LINE2', 'ADDR3':'accounts.ADDRESS1_LINE3',
        'BILLINGCITY':'accounts.ADDRESS1_CITY', 'BILLINGSTATE':'states.STATE_CODE',
        'OGSTATECODE':'accounts.ADDRESS1_STATEORPROVINCE', 'BILLINGPOSTALCODE':'accounts.ADDRESS1_POSTALCODE',
        'BILLINGCOUNTRY':'countries.COUNTRY_CODE', 'OGCOUNTRYCODE':'accounts.ADDRESS1_COUNTRY',
        'DOSEPARATE__FINSERV__SOURCESYSTEMID__C':'households.TARGETCRMHOUSEHOLDSOURCESYSTEMID',
        'LEGACYPORTFOLIOSYSTEMHHID':'accounts.SI_PORTFOLIOSYSTEMCLIENTID',
        'FINSERV__REVIEWFREQUENCY__C':'accounts.SI_REVIEWFREQUENCY_FORMATTEDVALUE',
        'BFFS_LEGACYSTARTDATE__C':'accounts.SI_STARTDATE', 'FINSERV__LASTREVIEW__C':'accounts.SI_LASTREVIEWDATE',
        'FINSERV__NEXTREVIEW__C':'accounts.SI_NEXTREVIEWDATE',
        'WAA_CONSENT__C':'accounts.FP_CONSENTAPPROACH_FORMATTEDVALUE',
        'MAIL_MERGE_FIRST_AND_LAST__C':'accounts.NAME_R', 'MAIL_MERGE_FIRST_ONLY__C':'accounts.SI_FIRSTNAME',
        'IS_RCP_CLIENT__C':'accounts.FP_INITIALSOURCEOFBUSINESS_FORMATTEDVALUE',
        'REFERRAL__C':'referrals.SALESFORCEID', 'SOURCEFORREFERRAL':'accounts.FP_INITIALSOURCEOFBUSINESS_FORMATTEDVALUE',
        'SOURCE_OF_BUSINESS':'accounts.FP_INITIALSOURCEOFBUSINESS_FORMATTEDVALUE',
    }
    request.mappings = [MappingSqlMappingItem(target_column=target,source_columns=[source],rule='Direct') for target,source in direct.items()]
    for target,value in {'TRANSACTION_FIRM__C':'fixture-firm','PARENTID':'fixture-office',
                         'BFFS_CLIENTSTARTDATE__C':'2026-01-01','RECORDTYPEID':'fixture-type','MASTER_PAYOUT_DATE__C':'1/1/1900'}.items():
        request.mappings.append(MappingSqlMappingItem(target_column=target,mapping_mode='attribute',constant_value=value))
    for target,expression in {'LEGACY_ID__C':"'FPT_DYN_' || accounts.ACCOUNTID",
        'HOUSEHOLD_TYPE__C':'''CASE accounts.CUSTOMERTYPECODE_FORMATTEDVALUE WHEN 'Household' THEN 'Client Relationship' WHEN 'Institution' THEN 'Institutional Client' ELSE NULL END AS "Household_Type__c"''',
        'FINSERV__STATUS__C':"'Current Client'", 'DELIVERY_CONSENT__C':"'Electronic'"}.items():
        request.mappings.append(MappingSqlMappingItem(target_column=target,expression=expression,rule='Custom'))
    request.mappings.extend(MappingSqlMappingItem(target_column=target,status='UNMAPPED') for target in ['OWNERNAME','LEGACY_FIRM_INFO__C'])
    assert len(request.mappings) == 37
    before = request.model_dump()
    nodes = {node.relation_id:node for node in request.relation_graph.nodes}
    adapted, notes = MappingSqlService._bind_connected_cte_outputs(request,nodes,{node.alias.upper():node.relation_id for node in nodes.values()})
    assert request.model_dump() == before
    assert len(adapted.mappings) == 37
    rows = {row.target_column:row for row in adapted.mappings}
    assert rows['LEGACY_ID__C'].expression == "'FPT_DYN_' || cte_jimshh.LegacyCRMID"
    assert rows['MAIL_MERGE_FIRST_AND_LAST__C'].source_columns == ['cte_jimshh.MailMergeFirstLast']
    # Two exposed first-name passthroughs are deliberately not guessed between.
    assert rows['MAIL_MERGE_FIRST_ONLY__C'].source_columns == ['accounts.SI_FIRSTNAME']
    assert rows['WAA_CONSENT__C'].source_columns == ['accounts.FP_CONSENTAPPROACH_FORMATTEDVALUE']
    assert rows['IS_RCP_CLIENT__C'].source_columns == ['cte_jimshh."SoBName"']
    assert rows['HOUSEHOLD_TYPE__C'].expression == before['mappings'][-5]['expression']
    assert rows['OWNERNAME'].status == 'UNMAPPED'
    assert len(notes) == 18


def test_transformed_output_cannot_substitute_raw_column():
    from app.core.mapping_sql import MappingSqlService
    with pytest.raises(ValueError, match='disconnected from the driving relation'):
        MappingSqlService(session=None, analyst_client=None).compile(_request('NAME'))
