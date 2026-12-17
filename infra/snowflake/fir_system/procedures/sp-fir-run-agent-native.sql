-- Budgeted FIR execution using the Cortex SQL API under the calling role.
-- The lock covers admission only. Never hold it during agent or tool execution.
CREATE OR REPLACE PROCEDURE __STTM_METADATA_NAMESPACE__.SP_FIR_RUN_AGENT_NATIVE(TASK_PAYLOAD VARIANT DEFAULT NULL)
RETURNS VARIANT
LANGUAGE SQL
EXECUTE AS CALLER
AS
$$
DECLARE
    v_run_id VARCHAR DEFAULT 'firrun_' || REPLACE(UUID_STRING(), '-', '');
    v_started TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP();
    v_task VARCHAR DEFAULT COALESCE(TASK_PAYLOAD:task_type::VARCHAR, 'stream_triggered');
    v_options VARIANT DEFAULT COALESCE(TASK_PAYLOAD:processing_options, OBJECT_CONSTRUCT());
    v_scope VARIANT DEFAULT COALESCE(TASK_PAYLOAD:precomputation_context, OBJECT_CONSTRUCT());
    v_job VARCHAR DEFAULT NULLIF(TASK_PAYLOAD:learning_job_id::VARCHAR, '');
    v_asset VARCHAR DEFAULT COALESCE(NULLIF(v_options:priority_asset_id::VARCHAR, ''), NULLIF(v_scope:sql_asset_id::VARCHAR, ''));
    v_project VARCHAR DEFAULT NULLIF(v_scope:project_id::VARCHAR, '');
    v_sttm VARCHAR DEFAULT NULLIF(v_scope:sttm_id::VARCHAR, '');
    v_publication VARCHAR;
    v_scope_count NUMBER DEFAULT 0;
    v_proven_count NUMBER DEFAULT 0;
    v_new_count NUMBER DEFAULT 0;
    v_recommendation_count NUMBER DEFAULT 0;
    v_batch NUMBER DEFAULT LEAST(100,GREATEST(1,COALESCE(TASK_PAYLOAD:batch_size::NUMBER,10)));
    v_docs NUMBER;
    v_pending VARIANT;
    v_message VARIANT;
    v_request VARCHAR;
    v_response VARIANT;
    v_status VARCHAR DEFAULT 'failed';
    v_errors ARRAY DEFAULT ARRAY_CONSTRUCT();
    v_called BOOLEAN DEFAULT FALSE;
    v_input NUMBER DEFAULT 0;
    v_output NUMBER DEFAULT 0;
    v_total NUMBER;
    v_tools NUMBER DEFAULT 0;
    v_failed_tools ARRAY DEFAULT ARRAY_CONSTRUCT();
    v_requests NUMBER DEFAULT GREATEST(0, COALESCE(TASK_PAYLOAD:daily_request_limit::NUMBER, 50));
    v_tokens NUMBER DEFAULT GREATEST(0, COALESCE(TASK_PAYLOAD:daily_token_limit::NUMBER, 20000000));
    v_parallel NUMBER DEFAULT GREATEST(1, COALESCE(TASK_PAYLOAD:max_concurrency::NUMBER, 2));
    v_reserve NUMBER DEFAULT CEIL(v_tokens / GREATEST(1, v_requests));
    v_count_requests NUMBER;
    v_count_tokens NUMBER;
    v_active NUMBER;
BEGIN
    IF (v_job IS NOT NULL) THEN
        -- Use the persisted job's scope. Published mapping evidence has an STTM
        -- identity, while uploaded document evidence has a SQL asset identity.
        SELECT MAX(TO_VARCHAR(PROJECT_ID)) INTO :v_project
        FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_LEARNING_JOBS
        WHERE LEARNING_JOB_ID = :v_job AND ASSET_ID = :v_asset;
        IF (v_project IS NULL) THEN
            RETURN OBJECT_CONSTRUCT('status', 'scope_missing', 'agent_invoked', FALSE);
        END IF;
        SELECT MAX(NULLIF(i.PAYLOAD:sttm_id::VARCHAR, '')) INTO :v_sttm
        FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_LEARNING_WORK_ITEMS i
        WHERE i.LEARNING_JOB_ID = :v_job AND i.WORK_ITEM_TYPE = 'agent_semantic_enrichment';
        IF (v_sttm IS NULL AND STARTSWITH(v_asset, 'sttm_')) THEN
            -- Existing publication jobs predate the explicit STTM identity on the item.
            SELECT IFF(COUNT(DISTINCT p.PATTERN_PAYLOAD:provenance:sttm_id::VARCHAR) = 1,
                       MAX(p.PATTERN_PAYLOAD:provenance:sttm_id::VARCHAR), NULL)
            INTO :v_sttm
            FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_LEARNING_WORK_ITEMS i
            JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_TARGET_MAPPING_PATTERNS p
                ON p.PATTERN_ID = i.PAYLOAD:pattern_id::VARCHAR
            WHERE i.LEARNING_JOB_ID = :v_job AND i.WORK_ITEM_TYPE = 'semantic_enrichment'
              AND p.PATTERN_PAYLOAD:provenance:asset_id::VARCHAR = :v_asset;
            IF (v_sttm IS NULL) THEN
                RETURN OBJECT_CONSTRUCT('status', 'scope_missing', 'agent_invoked', FALSE);
            END IF;
        END IF;
        SELECT MAX(NULLIF(i.PAYLOAD:publication_version_id::VARCHAR, '')) INTO :v_publication
        FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_LEARNING_WORK_ITEMS i
        WHERE i.LEARNING_JOB_ID = :v_job AND i.WORK_ITEM_TYPE = 'agent_semantic_enrichment';
        IF (v_sttm IS NOT NULL AND v_publication IS NULL) THEN
            SELECT IFF(COUNT(DISTINCT p.PATTERN_PAYLOAD:provenance:publication_version_id::VARCHAR)=1,
                       MAX(p.PATTERN_PAYLOAD:provenance:publication_version_id::VARCHAR), NULL)
            INTO :v_publication FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_LEARNING_WORK_ITEMS i
            JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_TARGET_MAPPING_PATTERNS p
              ON p.PATTERN_ID=i.PAYLOAD:pattern_id::VARCHAR
            WHERE i.LEARNING_JOB_ID=:v_job AND i.WORK_ITEM_TYPE='semantic_enrichment';
            IF (v_publication IS NULL) THEN
                RETURN OBJECT_CONSTRUCT('status','scope_missing','agent_invoked',FALSE);
            END IF;
        END IF;
        v_scope := OBJECT_CONSTRUCT('project_id', v_project, 'sttm_id', v_sttm, 'publication_version_id', v_publication,
                                    'sql_asset_id', IFF(v_sttm IS NULL, v_asset, NULL));
    ELSEIF (v_asset IS NOT NULL) THEN
        SELECT MAX(TO_VARCHAR(PROJECT_ID)) INTO :v_project
        FROM __STTM_METADATA_NAMESPACE__.TBL_WORKBENCH_CLIENT_SQL_ASSETS
        WHERE SQL_ASSET_ID=:v_asset AND (:v_project IS NULL OR TO_VARCHAR(PROJECT_ID)=:v_project);
        IF (v_project IS NULL) THEN
            RETURN OBJECT_CONSTRUCT('status','scope_missing','agent_invoked',FALSE);
        END IF;
        v_scope := OBJECT_INSERT(v_scope, 'sql_asset_id', v_asset, TRUE);
        v_scope := OBJECT_INSERT(v_scope, 'project_id', v_project, TRUE);
    END IF;

    -- Scheduled work is restricted to one persisted project at a time.
    IF (v_project IS NULL) THEN
        SELECT MIN_BY(TO_VARCHAR(f.PROJECT_ID), f.CREATED_AT) INTO :v_project
        FROM __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_CONTEXT_EVIDENCE e
          ON e.EVIDENCE_CONTEXT_ID = f.EVIDENCE_CONTEXT_ID AND e.EVIDENCE_STATUS = 'ready'
        WHERE f.PROJECT_ID IS NOT NULL
          AND f.PROCESSING_STAGE IN ('pending','feedback_collected','inference_generated');
        IF (v_project IS NULL) THEN
            RETURN OBJECT_CONSTRUCT('status', 'no_work', 'agent_invoked', FALSE);
        END IF;
        v_scope := OBJECT_INSERT(v_scope, 'project_id', v_project, TRUE);
    END IF;

    SELECT COALESCE(OBJECT_AGG(PROCESSING_STAGE, TO_VARIANT(ITEMS)), OBJECT_CONSTRUCT()) INTO :v_pending
    FROM (
        SELECT f.PROCESSING_STAGE, COUNT(*) AS ITEMS
        FROM __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_CONTEXT_EVIDENCE e
          ON e.EVIDENCE_CONTEXT_ID = f.EVIDENCE_CONTEXT_ID AND e.EVIDENCE_STATUS = 'ready'
        WHERE f.PROCESSING_STAGE IN ('pending', 'feedback_collected', 'inference_generated')
          AND (:v_project IS NULL OR TO_VARCHAR(f.PROJECT_ID) = :v_project)
          AND (:v_sttm IS NULL OR TO_VARCHAR(f.STTM_ID) = :v_sttm)
          AND (:v_asset IS NULL OR :v_sttm IS NOT NULL OR f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR = :v_asset)
        GROUP BY f.PROCESSING_STAGE
    );
    SELECT COUNT(*) INTO :v_docs
    FROM __STTM_METADATA_NAMESPACE__.TBL_WORKBENCH_CLIENT_SQL_ASSETS a
    WHERE a.STATUS = 'active' AND (:v_asset IS NULL OR a.SQL_ASSET_ID = :v_asset)
      AND NOT EXISTS (
        SELECT 1 FROM __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
        WHERE f.SOURCE_TYPE = 'document_upload' AND f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR = a.SQL_ASSET_ID
      );
    IF (v_task = 'stream_triggered') THEN
        -- Wakeup bookkeeping only. Durable ready rows drive future batches.
        BEGIN
            INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_STREAM_DRAIN (STREAM_NAME, DRAINED_AT)
                SELECT 'STM_FIR_CONTEXT_EVIDENCE', CURRENT_TIMESTAMP()
                FROM __STTM_METADATA_NAMESPACE__.STM_FIR_CONTEXT_EVIDENCE WHERE 0 = 1;
        EXCEPTION WHEN OTHER THEN
            NULL;
        END;
    END IF;
    IF (v_task = 'stream_triggered' AND ARRAY_SIZE(OBJECT_KEYS(v_pending)) = 0 AND v_docs = 0) THEN
        RETURN OBJECT_CONSTRUCT('status', 'no_work', 'agent_invoked', FALSE);
    END IF;

    BEGIN
        BEGIN TRANSACTION;
        UPDATE __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_ADMISSION SET TOUCHED_AT = CURRENT_TIMESTAMP()
        WHERE ADMISSION_KEY = 'agent';
        IF (COALESCE(SQLROWCOUNT, 0) <> 1) THEN
            ROLLBACK;
            RETURN OBJECT_CONSTRUCT('status', 'budget_ledger_unavailable', 'agent_invoked', FALSE);
        END IF;
        UPDATE __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER
        SET STATUS = 'abandoned', COMPLETED_AT = CURRENT_TIMESTAMP()
        WHERE STATUS = 'running' AND STARTED_AT <= DATEADD('minute', -20, CURRENT_TIMESTAMP());
        SELECT COALESCE(SUM(IFF(RUN_DATE = CURRENT_DATE(), REQUEST_COUNT, 0)), 0),
               COALESCE(SUM(IFF(RUN_DATE = CURRENT_DATE(), TOTAL_TOKENS, 0)), 0),
               COALESCE(COUNT_IF(STATUS = 'running'), 0)
        INTO :v_count_requests, :v_count_tokens, :v_active
        FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER
        WHERE RUN_DATE = CURRENT_DATE() OR STATUS = 'running';
        IF (v_active >= v_parallel OR v_count_requests >= v_requests OR v_count_tokens >= v_tokens OR v_count_tokens + v_reserve > v_tokens) THEN
            ROLLBACK;
            RETURN OBJECT_CONSTRUCT('status', IFF(v_active >= v_parallel, 'concurrency_limit', 'budget_exhausted'),
                                    'agent_invoked', FALSE);
        END IF;
        INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER
            (RUN_ID, TRIGGER_REASON, ASSET_ID, STATUS, REQUEST_COUNT, TOTAL_TOKENS)
        VALUES (:v_run_id, :v_task, :v_asset, 'running', 1, :v_reserve);
        INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_EVIDENCE
            (RUN_ID,FIR_RECORD_ID,PROJECT_ID,STTM_ID,SQL_ASSET_ID,PUBLICATION_VERSION_ID)
        SELECT :v_run_id, f.FIR_RECORD_ID, TO_VARCHAR(f.PROJECT_ID), TO_VARCHAR(f.STTM_ID),
               f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR,
               COALESCE(f.FEEDBACK_PAYLOAD:publication_version_id::VARCHAR, f.FEEDBACK_PAYLOAD:version_id::VARCHAR)
        FROM __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_CONTEXT_EVIDENCE e
          ON e.EVIDENCE_CONTEXT_ID=f.EVIDENCE_CONTEXT_ID AND e.EVIDENCE_STATUS='ready'
        WHERE TO_VARCHAR(f.PROJECT_ID)=:v_project
          AND (:v_sttm IS NULL OR TO_VARCHAR(f.STTM_ID)=:v_sttm)
          AND (:v_publication IS NULL OR COALESCE(f.FEEDBACK_PAYLOAD:publication_version_id::VARCHAR,
                 f.FEEDBACK_PAYLOAD:version_id::VARCHAR)=:v_publication)
          AND (:v_asset IS NULL OR :v_sttm IS NOT NULL OR f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR=:v_asset)
          AND (f.PROCESSING_STAGE IN ('pending','feedback_collected','inference_generated')
               OR (:v_job IS NOT NULL AND f.PROCESSING_STAGE='completed'))
        QUALIFY ROW_NUMBER() OVER (ORDER BY f.CREATED_AT, f.FIR_RECORD_ID) <= :v_batch;
        SELECT COUNT(*) INTO :v_scope_count FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_EVIDENCE WHERE RUN_ID=:v_run_id;
        IF (v_scope_count=0) THEN
            ROLLBACK;
            RETURN OBJECT_CONSTRUCT('status', IFF(v_job IS NULL,'no_work','scope_pending'), 'agent_invoked',FALSE);
        END IF;
        -- Prior learning is reusable only for the exact, completed evidence
        -- record in this admitted run. The server records the reuse itself.
        INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_OUTCOMES (RUN_ID,FIR_RECORD_ID,OUTCOME_KIND,OUTCOME_ID)
        SELECT :v_run_id, a.FIR_RECORD_ID, 'reused_recommendation', r.AGENT_RECOMMENDATION_ID
        FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_EVIDENCE a
        JOIN __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f ON f.FIR_RECORD_ID=a.FIR_RECORD_ID AND f.PROCESSING_STAGE='completed'
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_RECOMMENDATIONS r ON r.FIR_RECORD_ID=f.FIR_RECORD_ID AND r.STATUS='active'
        WHERE a.RUN_ID=:v_run_id
        QUALIFY ROW_NUMBER() OVER (PARTITION BY a.FIR_RECORD_ID ORDER BY r.CREATED_AT DESC,r.AGENT_RECOMMENDATION_ID)=1;
        COMMIT;
    EXCEPTION WHEN OTHER THEN
        ROLLBACK;
        RETURN OBJECT_CONSTRUCT('status', 'budget_ledger_unavailable', 'agent_invoked', FALSE);
    END;

    BEGIN
        v_message := OBJECT_CONSTRUCT('task_type', v_task, 'fir_run_id', v_run_id,
            'batch_size', LEAST(100, GREATEST(1, COALESCE(TASK_PAYLOAD:batch_size::NUMBER, 10))),
            'pending_counts', v_pending, 'unprocessed_document_count', v_docs,
            'work_scope', v_scope, 'processing_options', v_options,
            'instructions', 'Pass fir_run_id as the FIR_RUN_ID argument to every tool. Only the admitted evidence is available. Use the ready FIR context and active FIR goals. Pass the exact project, STTM, context and SQL asset identifiers from work_scope to ReadPendingFIR. If work_scope contains sql_asset_id, pass that ID to ReadDocuments even if the document was processed before. Process only the scoped evidence. When scope is empty, read a bounded batch of ready feedback, conversation, publication and document evidence. Use the deterministic document analysis and resolved semantic evidence for table, join, column and rule claims. Record Q1, Q2, Q3, Q5, Q6 and Q7 as inferences, Q4 and Q10 as feedback questions, and Q8 and Q9 as recommendations. Preserve evidence authority, use the exact FIR record IDs returned by the tools, deduplicate against existing evidence, and persist supported inferences and recommendations through the tools. StoreRecommendation records invocation provenance on the server. Existing recommendations remain valid evidence and should be reused when appropriate. Use RecordNoChange if an existing active inference for the exact record already supports the decision and no new recommendation is justified.');
        v_request := TO_JSON(OBJECT_CONSTRUCT('messages', ARRAY_CONSTRUCT(OBJECT_CONSTRUCT(
            'role', 'user', 'content', ARRAY_CONSTRUCT(OBJECT_CONSTRUCT('type', 'text', 'text', TO_JSON(v_message))))),
            'stream', FALSE));
        v_called := TRUE;
        SELECT TRY_PARSE_JSON(SNOWFLAKE.CORTEX.DATA_AGENT_RUN('__STTM_METADATA_NAMESPACE__.AGT_FIR_SYSTEM', :v_request))
        INTO :v_response;
        IF (v_response IS NULL OR COALESCE(ARRAY_SIZE(v_response:content), 0) = 0
            OR LOWER(COALESCE(v_response:status::VARCHAR, 'completed')) NOT IN ('completed', 'success')
            OR NULLIF(v_response:error::VARCHAR, 'null') IS NOT NULL
            OR COALESCE(ARRAY_SIZE(v_response:errors), 0) > 0
            OR COALESCE(ARRAY_SIZE(v_response:warnings), 0) > 0) THEN
            v_status := 'agent_error';
            v_errors := ARRAY_CONSTRUCT(COALESCE(v_response:error::VARCHAR, v_response:errors::VARCHAR,
                                                   v_response:warnings::VARCHAR, 'Cortex returned no agent output.'));
        ELSE
            -- The response envelope can succeed even when a tool is denied or a
            -- FIR procedure returns a rejected result inside a successful call.
            WITH results AS (
                SELECT VALUE:tool_result AS tool
                FROM TABLE(FLATTEN(INPUT => GET(:v_response, 'content')))
                WHERE VALUE:type::VARCHAR = 'tool_result'
            ), procedure_results AS (
                SELECT r.tool:name::VARCHAR AS tool_name,
                       COALESCE(c.VALUE:json, TRY_PARSE_JSON(c.VALUE:text::VARCHAR)) AS payload
                FROM results r, LATERAL FLATTEN(INPUT => r.tool:content) c
            ), outcomes AS (
                SELECT tool:name::VARCHAR AS tool_name, tool:status::VARCHAR AS outcome,
                       NULLIF(tool:error::VARCHAR, 'null') IS NOT NULL AS has_error
                FROM results
                UNION ALL
                SELECT tool_name, payload:status::VARCHAR, NULLIF(payload:error::VARCHAR, 'null') IS NOT NULL
                FROM procedure_results
                UNION ALL
                SELECT tool_name, returned_value:status::VARCHAR,
                       NULLIF(returned_value:error::VARCHAR, 'null') IS NOT NULL
                FROM (
                    SELECT tool_name, COALESCE(TRY_PARSE_JSON(payload:result_set:data[0][0]::VARCHAR),
                                               payload:result_set:data[0][0]) AS returned_value
                    FROM procedure_results
                )
            )
            SELECT COALESCE(ARRAY_AGG(DISTINCT COALESCE(tool_name, 'unknown tool')), ARRAY_CONSTRUCT())
            INTO :v_failed_tools
            FROM outcomes
            WHERE has_error OR LOWER(outcome) IN (
                'error', 'failed', 'failure', 'rejected', 'denied', 'cancelled', 'canceled',
                'timeout', 'timed_out', 'not_executed', 'permission_denied'
            );
            IF (ARRAY_SIZE(v_failed_tools) > 0) THEN
                v_status := 'agent_error';
                v_errors := ARRAY_CONSTRUCT('FIR tool failed or rejected a result: ' || ARRAY_TO_STRING(v_failed_tools, ', '));
            ELSE
                v_status := 'success';
            END IF;
        END IF;
    EXCEPTION WHEN OTHER THEN
        v_status := 'agent_error';
        v_errors := ARRAY_CONSTRUCT(SQLERRM);
    END;

    SELECT COALESCE(SUM(VALUE:input_tokens:total::NUMBER), 0),
           COALESCE(SUM(VALUE:output_tokens:total::NUMBER), 0)
    INTO :v_input, :v_output
    FROM TABLE(FLATTEN(INPUT => GET_PATH(:v_response, 'metadata.usage.tokens_consumed')));
    IF (v_status = 'success') THEN
        SELECT COUNT(DISTINCT a.FIR_RECORD_ID),
               COUNT(DISTINCT IFF(o.OUTCOME_KIND='new_recommendation',o.OUTCOME_ID,NULL)),
               COUNT(DISTINCT r.AGENT_RECOMMENDATION_ID)
        INTO :v_proven_count, :v_new_count, :v_recommendation_count
        FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_EVIDENCE a
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_OUTCOMES o ON o.RUN_ID=a.RUN_ID AND o.FIR_RECORD_ID=a.FIR_RECORD_ID
        LEFT JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_RECOMMENDATIONS r ON r.AGENT_RECOMMENDATION_ID=o.OUTCOME_ID
            AND r.FIR_RECORD_ID=a.FIR_RECORD_ID AND r.STATUS='active'
        LEFT JOIN __STTM_METADATA_NAMESPACE__.TBL_WORKBENCH_INFERENCES i ON i.INFERENCE_ID=o.OUTCOME_ID AND i.REQUEST_ID=a.FIR_RECORD_ID
            AND TO_VARCHAR(i.PROJECT_ID)=a.PROJECT_ID AND i.STATUS='active'
        WHERE a.RUN_ID=:v_run_id AND (
            (o.OUTCOME_KIND IN ('new_recommendation','reused_recommendation') AND r.AGENT_RECOMMENDATION_ID IS NOT NULL)
            OR (o.OUTCOME_KIND='no_change' AND i.INFERENCE_ID IS NOT NULL));
        IF (v_proven_count <> v_scope_count) THEN
            v_status := 'agent_error';
            v_errors := ARRAY_CONSTRUCT('FIR did not persist or verify recommendations for every admitted evidence record.');
        END IF;
    END IF;
    v_input := COALESCE(v_response:usage:input_tokens::NUMBER, v_response:usage:prompt_tokens::NUMBER, v_input);
    v_output := COALESCE(v_response:usage:output_tokens::NUMBER, v_response:usage:completion_tokens::NUMBER, v_output);
    v_total := COALESCE(v_response:usage:total_tokens::NUMBER, NULLIF(v_input + v_output, 0), v_reserve);
    SELECT COUNT(*) INTO :v_tools FROM TABLE(FLATTEN(INPUT => GET(:v_response, 'content')))
    WHERE VALUE:type::VARCHAR IN ('tool_use', 'tool_result');
    UPDATE __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER
    SET STATUS = :v_status, INPUT_TOKENS = :v_input, OUTPUT_TOKENS = :v_output, TOTAL_TOKENS = :v_total,
        COMPLETED_AT = CURRENT_TIMESTAMP(), METADATA = OBJECT_CONSTRUCT('runner', 'data_agent_run', 'errors', :v_errors)
    WHERE RUN_ID = :v_run_id AND STATUS = 'running';
    INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_OBSERVABILITY (
        RUN_ID, TRIGGER_REASON, PROJECT_ID, ASSET_ID, AGENT_NAME, TOOL_NAME, STATUS,
        TARGET_ROW_COUNT, AGENT_REQUEST_COUNT, INPUT_TOKENS, OUTPUT_TOKENS, TOTAL_TOKENS,
        TOOL_CALL_COUNT, DURATION_MS, RESULT_VALIDATION_STATUS, STARTED_AT, COMPLETED_AT, METADATA
    ) SELECT :v_run_id, :v_task, :v_project, :v_asset, 'AGT_FIR_SYSTEM', 'DATA_AGENT_RUN', :v_status,
        COALESCE(GET(:v_options, 'target_row_count')::NUMBER, 0), 1, :v_input, :v_output, :v_total,
        :v_tools, DATEDIFF('millisecond', :v_started, CURRENT_TIMESTAMP()), IFF(:v_status='success','persisted_outcomes_verified','agent_response_unverified'),
        :v_started, CURRENT_TIMESTAMP(), OBJECT_CONSTRUCT('work_scope', :v_scope, 'error_summary', ARRAY_TO_STRING(:v_errors, '; '));
    RETURN OBJECT_CONSTRUCT('status', v_status, 'agent_invoked', v_called,
                            'observability_run_id', v_run_id, 'errors', v_errors,
                            'persisted_agent_outcomes_verified', v_status='success',
                            'outcome_kind', IFF(v_status='success', IFF(v_new_count>0,'persisted_learning',IFF(v_recommendation_count>0,'verified_reuse','verified_no_change')),NULL),
                            'verified_evidence_count', v_proven_count,
                            'context_built', OBJECT_CONSTRUCT('pending_counts', v_pending, 'unprocessed_document_count', v_docs));
END;
$$;
