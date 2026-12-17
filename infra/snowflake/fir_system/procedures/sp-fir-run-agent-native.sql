-- Admission rows are not an authorization boundary for roles that can write them.
-- Keep runner/table grants restricted to the existing trusted service role.
CREATE OR REPLACE VIEW __STTM_METADATA_NAMESPACE__.VW_FIR_PRECOMPUTE_ELIGIBLE AS
SELECT p.*
FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_PRECOMPUTE_CONTEXTS p
JOIN __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
  ON f.FIR_RECORD_ID=p.FIR_RECORD_ID AND f.PROJECT_ID IS NULL AND f.STTM_ID IS NULL
 AND f.SOURCE_EVENT_TYPE='semantic.precomputed' AND f.CONTEXT_KEY=p.CONTEXT_KEY
 AND f.EVIDENCE_CONTEXT_ID=p.EVIDENCE_CONTEXT_ID
JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_CONTEXT_EVIDENCE e
  ON e.EVIDENCE_CONTEXT_ID=p.EVIDENCE_CONTEXT_ID AND e.PROJECT_ID IS NULL AND e.STTM_ID IS NULL
 AND e.CONTEXT_KEY=p.CONTEXT_KEY AND e.SEMANTIC_HASH=p.SEMANTIC_HASH
 AND e.EVIDENCE_STATUS='ready' AND e.EVIDENCE_PAYLOAD=p.SEMANTIC_SNAPSHOT
WHERE p.STATUS IN ('ready','completed','exhausted')
  AND f.FEEDBACK_PAYLOAD=p.SEMANTIC_SNAPSHOT
  AND e.EVIDENCE_PAYLOAD:kind::VARCHAR='semantic_precomputation'
  AND e.EVIDENCE_PAYLOAD:inference_ready::BOOLEAN=TRUE
  AND ARRAY_SIZE(e.EVIDENCE_PAYLOAD:semantic_context)>0
  AND ARRAY_SIZE(e.EVIDENCE_PAYLOAD:readable_evidence_ids)>0;

CREATE OR REPLACE VIEW __STTM_METADATA_NAMESPACE__.VW_FIR_SCOPED_EVIDENCE AS
SELECT a.RUN_ID,a.FIR_RECORD_ID,a.PROJECT_ID,a.STTM_ID,a.SQL_ASSET_ID,a.PUBLICATION_VERSION_ID,
       a.UPLOAD_REQUEST_ID,a.PROCESSING_GENERATION,a.CONTEXT_KEY,
       NULL::VARCHAR AS PRECOMPUTE_ID, NULL::VARCHAR AS SEMANTIC_HASH,
       NULL::VARCHAR AS EVIDENCE_CONTEXT_ID
FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_EVIDENCE a
JOIN __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
  ON f.FIR_RECORD_ID=a.FIR_RECORD_ID AND TO_VARCHAR(f.PROJECT_ID)=a.PROJECT_ID
 AND COALESCE(TO_VARCHAR(f.STTM_ID),'')=COALESCE(a.STTM_ID,'')
 AND COALESCE(f.CONTEXT_KEY,'')=COALESCE(a.CONTEXT_KEY,'')
 AND COALESCE(f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR,'')=COALESCE(a.SQL_ASSET_ID,'')
 AND COALESCE(f.FEEDBACK_PAYLOAD:publication_version_id::VARCHAR,
              f.FEEDBACK_PAYLOAD:version_id::VARCHAR,'')=COALESCE(a.PUBLICATION_VERSION_ID,'')
 AND COALESCE(f.FEEDBACK_PAYLOAD:upload_request_id::VARCHAR,'')=COALESCE(a.UPLOAD_REQUEST_ID,'')
 AND COALESCE(f.FEEDBACK_PAYLOAD:processing_generation::VARCHAR,'')=COALESCE(a.PROCESSING_GENERATION,'')
JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_CONTEXT_EVIDENCE context ON context.EVIDENCE_CONTEXT_ID=f.EVIDENCE_CONTEXT_ID
 AND TO_VARCHAR(context.PROJECT_ID)=a.PROJECT_ID
 AND COALESCE(context.STTM_ID,'')=COALESCE(a.STTM_ID,'')
 AND context.CONTEXT_KEY=COALESCE(f.CONTEXT_KEY,f.FEEDBACK_PAYLOAD:context_key::VARCHAR,f.FIR_RECORD_KEY)
 AND COALESCE(context.EVIDENCE_PAYLOAD:feedback:publication_version_id::VARCHAR,
              context.EVIDENCE_PAYLOAD:feedback:version_id::VARCHAR,'')=COALESCE(a.PUBLICATION_VERSION_ID,'')
 AND COALESCE(context.EVIDENCE_PAYLOAD:feedback:upload_request_id::VARCHAR,'')=COALESCE(a.UPLOAD_REQUEST_ID,'')
 AND COALESCE(context.EVIDENCE_PAYLOAD:feedback:processing_generation::VARCHAR,'')=COALESCE(a.PROCESSING_GENERATION,'')
WHERE NULLIF(TRIM(a.PROJECT_ID),'') IS NOT NULL
  AND (a.SQL_ASSET_ID IS NULL OR (a.UPLOAD_REQUEST_ID IS NOT NULL AND a.PROCESSING_GENERATION IS NOT NULL))
UNION ALL
SELECT a.RUN_ID, a.FIR_RECORD_ID, NULL AS PROJECT_ID, NULL AS STTM_ID,
       NULL AS SQL_ASSET_ID, NULL AS PUBLICATION_VERSION_ID,
       NULL AS UPLOAD_REQUEST_ID, NULL AS PROCESSING_GENERATION, a.CONTEXT_KEY,
       a.PRECOMPUTE_ID, a.SEMANTIC_HASH, a.EVIDENCE_CONTEXT_ID
FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_PRECOMPUTE_RUN_EVIDENCE a
JOIN __STTM_METADATA_NAMESPACE__.VW_FIR_PRECOMPUTE_ELIGIBLE p
 ON p.PRECOMPUTE_ID=a.PRECOMPUTE_ID AND p.FIR_RECORD_ID=a.FIR_RECORD_ID
 AND p.EVIDENCE_CONTEXT_ID=a.EVIDENCE_CONTEXT_ID AND p.CONTEXT_KEY=a.CONTEXT_KEY
 AND p.SEMANTIC_HASH=a.SEMANTIC_HASH;

CREATE OR REPLACE VIEW __STTM_METADATA_NAMESPACE__.VW_FIR_ACTIVE_EVIDENCE AS
SELECT a.*
FROM __STTM_METADATA_NAMESPACE__.VW_FIR_SCOPED_EVIDENCE a
JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER run ON run.RUN_ID=a.RUN_ID
LEFT JOIN (SELECT DISTINCT LEARNING_JOB_ID,WORK_SCOPE
           FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_LEARNING_JOBS WHERE STATUS='running') job
  ON job.LEARNING_JOB_ID=run.METADATA:learning_job_id::VARCHAR AND job.WORK_SCOPE=run.WORK_SCOPE
LEFT JOIN (SELECT DISTINCT REQUEST_ID,PROCESSING_ID,PROJECT_ID,RESULT_PAYLOAD:asset_id::VARCHAR AS SQL_ASSET_ID
           FROM __STTM_METADATA_NAMESPACE__.TBL_SQL_UPLOAD_REQUESTS
           WHERE REQUEST_PAYLOAD:reuse_request_id IS NULL) upload
  ON upload.REQUEST_ID=a.UPLOAD_REQUEST_ID AND upload.PROCESSING_ID=a.PROCESSING_GENERATION
 AND upload.PROJECT_ID=a.PROJECT_ID AND upload.SQL_ASSET_ID=a.SQL_ASSET_ID
WHERE run.STATUS='running' AND run.COMPLETED_AT IS NULL AND run.EXPIRES_AT > CURRENT_TIMESTAMP()
  AND ((a.PRECOMPUTE_ID IS NULL AND run.WORK_SCOPE:project_id::VARCHAR=a.PROJECT_ID)
    OR (a.PRECOMPUTE_ID IS NOT NULL AND a.PROJECT_ID IS NULL
        AND run.WORK_SCOPE:scope_kind::VARCHAR='semantic_precomputation'
        AND run.WORK_SCOPE:precompute_id::VARCHAR=a.PRECOMPUTE_ID
        AND run.WORK_SCOPE:context_key::VARCHAR=a.CONTEXT_KEY
        AND run.WORK_SCOPE:semantic_hash::VARCHAR=a.SEMANTIC_HASH
        AND run.WORK_SCOPE:project_id IS NULL))
  AND (run.WORK_SCOPE:sttm_id IS NULL OR run.WORK_SCOPE:sttm_id::VARCHAR=a.STTM_ID)
  AND (run.WORK_SCOPE:context_key IS NULL OR run.WORK_SCOPE:context_key::VARCHAR=a.CONTEXT_KEY)
  AND (run.WORK_SCOPE:sql_asset_id IS NULL OR run.WORK_SCOPE:sql_asset_id::VARCHAR=a.SQL_ASSET_ID)
  AND (run.WORK_SCOPE:publication_version_id IS NULL OR run.WORK_SCOPE:publication_version_id::VARCHAR=a.PUBLICATION_VERSION_ID)
  AND (run.WORK_SCOPE:upload_request_id IS NULL OR run.WORK_SCOPE:upload_request_id::VARCHAR=a.UPLOAD_REQUEST_ID)
  AND (run.WORK_SCOPE:processing_generation IS NULL OR run.WORK_SCOPE:processing_generation::VARCHAR=a.PROCESSING_GENERATION)
  AND (run.METADATA:learning_job_id IS NULL OR job.LEARNING_JOB_ID IS NOT NULL)
  AND (a.SQL_ASSET_ID IS NULL OR upload.REQUEST_ID IS NOT NULL);

-- Server receipts are checked against persisted objects and the admitted record.
-- A failed batch may still have durable, valid per-record learning to reuse.
CREATE OR REPLACE VIEW __STTM_METADATA_NAMESPACE__.VW_FIR_VERIFIED_OUTCOMES AS
SELECT DISTINCT o.RUN_ID, o.FIR_RECORD_ID,
       IFF(o.OUTCOME_KIND='new_recommendation' AND r.STATUS='draft','curation_draft',o.OUTCOME_KIND) AS OUTCOME_KIND,
       o.OUTCOME_ID,
       a.PROJECT_ID, a.STTM_ID, a.SQL_ASSET_ID, a.PUBLICATION_VERSION_ID,
       a.UPLOAD_REQUEST_ID, a.PROCESSING_GENERATION, a.CONTEXT_KEY,
       r.STATUS AS RECOMMENDATION_STATUS
FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_OUTCOMES o
JOIN __STTM_METADATA_NAMESPACE__.VW_FIR_SCOPED_EVIDENCE a
  ON a.RUN_ID=o.RUN_ID AND a.FIR_RECORD_ID=o.FIR_RECORD_ID
JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER invocation
  ON invocation.RUN_ID=o.RUN_ID
JOIN __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
  ON f.FIR_RECORD_ID=a.FIR_RECORD_ID
 AND (TO_VARCHAR(f.PROJECT_ID)=a.PROJECT_ID OR (a.PRECOMPUTE_ID IS NOT NULL AND f.PROJECT_ID IS NULL))
 AND COALESCE(TO_VARCHAR(f.STTM_ID),'')=COALESCE(a.STTM_ID,'')
 AND COALESCE(f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR,'')=COALESCE(a.SQL_ASSET_ID,'')
 AND COALESCE(f.FEEDBACK_PAYLOAD:publication_version_id::VARCHAR,
              f.FEEDBACK_PAYLOAD:version_id::VARCHAR,'')=COALESCE(a.PUBLICATION_VERSION_ID,'')
LEFT JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_RECOMMENDATIONS r
  ON r.AGENT_RECOMMENDATION_ID=o.OUTCOME_ID AND r.FIR_RECORD_ID=a.FIR_RECORD_ID
 AND (r.APPLICABLE_PROJECTS[0]::VARCHAR=a.PROJECT_ID
   OR (a.PRECOMPUTE_ID IS NOT NULL AND ARRAY_SIZE(r.APPLICABLE_PROJECTS)=0
       AND r.CONTEXT_KEY=a.CONTEXT_KEY AND r.AGENT_PAYLOAD:precompute_id::VARCHAR=a.PRECOMPUTE_ID
       AND r.AGENT_PAYLOAD:semantic_hash::VARCHAR=a.SEMANTIC_HASH))
LEFT JOIN __STTM_METADATA_NAMESPACE__.TBL_SEMANTIC_BUNDLE_VERSIONS bundle
  ON bundle.BUNDLE_VERSION_ID=r.BUNDLE_VERSION_ID
 AND (bundle.PROJECT_ID=a.PROJECT_ID OR (a.PRECOMPUTE_ID IS NOT NULL AND bundle.PROJECT_ID IS NULL
      AND bundle.WORKSPACE_CONTEXT_KEY=a.CONTEXT_KEY AND bundle.WORKSPACE_CONTEXT_HASH=a.SEMANTIC_HASH))
 AND COALESCE(bundle.SQL_ASSET_ID,'')=COALESCE(a.SQL_ASSET_ID,'')
 AND COALESCE(bundle.STTM_ID,'')=COALESCE(a.STTM_ID,'')
 AND bundle.STATUS IN ('draft','active')
LEFT JOIN __STTM_METADATA_NAMESPACE__.TBL_WORKBENCH_INFERENCES i
  ON i.INFERENCE_ID=o.OUTCOME_ID AND i.REQUEST_ID=a.FIR_RECORD_ID
 AND (TO_VARCHAR(i.PROJECT_ID)=a.PROJECT_ID
   OR (a.PRECOMPUTE_ID IS NOT NULL AND i.PROJECT_ID IS NULL AND i.CONTEXT_KEY=a.CONTEXT_KEY))
 AND i.STATUS='active'
LEFT JOIN (SELECT DISTINCT RUN_ID,FIR_RECORD_ID FROM __STTM_METADATA_NAMESPACE__.VW_FIR_SCOPED_EVIDENCE) original_rec
  ON original_rec.RUN_ID=r.AGENT_PAYLOAD:fir_run_id::VARCHAR AND original_rec.FIR_RECORD_ID=a.FIR_RECORD_ID
LEFT JOIN (SELECT DISTINCT RUN_ID,FIR_RECORD_ID FROM __STTM_METADATA_NAMESPACE__.VW_FIR_SCOPED_EVIDENCE) original_inf
  ON original_inf.RUN_ID=i.PROVENANCE:fir_run_id::VARCHAR AND original_inf.FIR_RECORD_ID=a.FIR_RECORD_ID
WHERE o.CREATED_AT BETWEEN invocation.STARTED_AT AND LEAST(invocation.EXPIRES_AT,COALESCE(invocation.COMPLETED_AT,CURRENT_TIMESTAMP()))
  AND ((a.PRECOMPUTE_ID IS NULL AND invocation.WORK_SCOPE:project_id::VARCHAR=a.PROJECT_ID)
    OR (a.PRECOMPUTE_ID IS NOT NULL AND invocation.WORK_SCOPE:scope_kind::VARCHAR='semantic_precomputation'
        AND invocation.WORK_SCOPE:precompute_id::VARCHAR=a.PRECOMPUTE_ID
        AND invocation.WORK_SCOPE:context_key::VARCHAR=a.CONTEXT_KEY
        AND invocation.WORK_SCOPE:semantic_hash::VARCHAR=a.SEMANTIC_HASH
        AND invocation.WORK_SCOPE:project_id IS NULL))
  AND (invocation.WORK_SCOPE:sttm_id IS NULL OR invocation.WORK_SCOPE:sttm_id::VARCHAR=a.STTM_ID)
  AND (invocation.WORK_SCOPE:context_key IS NULL OR invocation.WORK_SCOPE:context_key::VARCHAR=a.CONTEXT_KEY)
  AND (invocation.WORK_SCOPE:sql_asset_id IS NULL OR invocation.WORK_SCOPE:sql_asset_id::VARCHAR=a.SQL_ASSET_ID)
  AND (invocation.WORK_SCOPE:publication_version_id IS NULL OR invocation.WORK_SCOPE:publication_version_id::VARCHAR=a.PUBLICATION_VERSION_ID)
  AND (invocation.WORK_SCOPE:upload_request_id IS NULL OR invocation.WORK_SCOPE:upload_request_id::VARCHAR=a.UPLOAD_REQUEST_ID)
  AND (invocation.WORK_SCOPE:processing_generation IS NULL OR invocation.WORK_SCOPE:processing_generation::VARCHAR=a.PROCESSING_GENERATION)
  AND (
    (o.OUTCOME_KIND IN ('new_recommendation','curation_draft')
     AND r.AGENT_PAYLOAD:fir_run_id::VARCHAR=o.RUN_ID
     AND r.CREATED_AT BETWEEN invocation.STARTED_AT AND o.CREATED_AT
     AND ((o.OUTCOME_KIND='new_recommendation' AND r.STATUS='active')
       OR (o.OUTCOME_KIND IN ('new_recommendation','curation_draft') AND r.STATUS='draft'
           AND bundle.BUNDLE_VERSION_ID IS NOT NULL)
       OR (o.OUTCOME_KIND='curation_draft' AND r.STATUS='active'
           AND bundle.BUNDLE_VERSION_ID IS NOT NULL)))
    OR (o.OUTCOME_KIND='reused_recommendation' AND r.STATUS='active'
        AND r.CREATED_AT <= invocation.STARTED_AT
        AND original_rec.RUN_ID IS NOT NULL)
    OR (o.OUTCOME_KIND='new_inference' AND i.PROVENANCE:fir_run_id::VARCHAR=o.RUN_ID
        AND i.PROVENANCE:fir_record_id::VARCHAR=a.FIR_RECORD_ID
        AND i.CREATED_AT BETWEEN invocation.STARTED_AT AND o.CREATED_AT)
    OR (o.OUTCOME_KIND='no_change' AND i.CREATED_AT <= invocation.STARTED_AT
        AND original_inf.RUN_ID IS NOT NULL
        AND NULLIF(TRIM(o.DETAIL:reason::VARCHAR),'') IS NOT NULL)
  );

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
    v_asset VARCHAR DEFAULT COALESCE(NULLIF(TRIM(v_options:priority_asset_id::VARCHAR), ''), NULLIF(TRIM(v_scope:sql_asset_id::VARCHAR), ''));
    v_project VARCHAR DEFAULT NULLIF(TRIM(v_scope:project_id::VARCHAR), '');
    v_sttm VARCHAR DEFAULT NULLIF(TRIM(v_scope:sttm_id::VARCHAR), '');
    v_publication VARCHAR DEFAULT NULLIF(TRIM(v_scope:publication_version_id::VARCHAR), '');
    v_context VARCHAR DEFAULT NULLIF(TRIM(v_scope:context_key::VARCHAR), '');
    v_upload VARCHAR DEFAULT NULLIF(TRIM(v_scope:upload_request_id::VARCHAR), '');
    v_generation VARCHAR DEFAULT NULLIF(TRIM(v_scope:processing_generation::VARCHAR), '');
    v_precompute VARCHAR DEFAULT NULLIF(TRIM(v_scope:precompute_id::VARCHAR),'');
    v_semantic_hash VARCHAR DEFAULT NULLIF(TRIM(v_scope:semantic_hash::VARCHAR),'');
    v_durable_scope VARIANT;
    v_matches NUMBER;
    v_admitted BOOLEAN DEFAULT FALSE;
    v_scope_count NUMBER DEFAULT 0;
    v_proven_count NUMBER DEFAULT 0;
    v_total_scope NUMBER DEFAULT 0;
    v_remaining NUMBER DEFAULT 0;
    v_drafts NUMBER DEFAULT 0;
    v_inferences NUMBER DEFAULT 0;
    v_scope_summary VARIANT;
    scope_summary PROCEDURE(project_id VARCHAR, sttm_id VARCHAR, asset_id VARCHAR, publication_id VARCHAR,
                            context_id VARCHAR, upload_id VARCHAR, generation_id VARCHAR)
        RETURNS VARIANT
        AS
        DECLARE
            summary VARIANT;
        BEGIN
            SELECT OBJECT_CONSTRUCT(
                'run_ids', COALESCE(ARRAY_AGG(DISTINCT o.RUN_ID),ARRAY_CONSTRUCT()),
                'total', COUNT(DISTINCT f.FIR_RECORD_ID),
                'remaining', COUNT(DISTINCT IFF(o.FIR_RECORD_ID IS NULL,f.FIR_RECORD_ID,NULL)),
                'recommendations', COUNT(DISTINCT IFF(o.RECOMMENDATION_STATUS='active',o.OUTCOME_ID,NULL)),
                'new_recommendations', COUNT(DISTINCT IFF(o.OUTCOME_KIND='new_recommendation',o.OUTCOME_ID,NULL)),
                'drafts', COUNT(DISTINCT IFF(o.RECOMMENDATION_STATUS='draft',o.OUTCOME_ID,NULL)),
                'inferences', COUNT(DISTINCT IFF(o.OUTCOME_KIND='new_inference',o.OUTCOME_ID,NULL)))
            INTO :summary
            FROM __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
            LEFT JOIN __STTM_METADATA_NAMESPACE__.VW_FIR_VERIFIED_OUTCOMES o ON o.FIR_RECORD_ID=f.FIR_RECORD_ID
            LEFT JOIN (SELECT DISTINCT PRECOMPUTE_ID,FIR_RECORD_ID,CONTEXT_KEY,SEMANTIC_HASH
                       FROM __STTM_METADATA_NAMESPACE__.VW_FIR_PRECOMPUTE_ELIGIBLE) p
              ON p.PRECOMPUTE_ID=:v_precompute AND p.FIR_RECORD_ID=f.FIR_RECORD_ID
             AND p.CONTEXT_KEY=:context_id AND p.SEMANTIC_HASH=:v_semantic_hash
            WHERE ((:v_precompute IS NULL AND TO_VARCHAR(f.PROJECT_ID)=:project_id)
               OR (:v_precompute IS NOT NULL AND f.PROJECT_ID IS NULL AND p.PRECOMPUTE_ID IS NOT NULL))
              AND (:sttm_id IS NULL OR TO_VARCHAR(f.STTM_ID)=:sttm_id)
              AND (:publication_id IS NULL OR COALESCE(f.FEEDBACK_PAYLOAD:publication_version_id::VARCHAR,
                   f.FEEDBACK_PAYLOAD:version_id::VARCHAR)=:publication_id)
              AND (:asset_id IS NULL OR f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR=:asset_id)
              AND (:context_id IS NULL OR f.CONTEXT_KEY=:context_id)
              AND (:upload_id IS NULL OR f.FEEDBACK_PAYLOAD:upload_request_id::VARCHAR=:upload_id)
              AND (:generation_id IS NULL OR f.FEEDBACK_PAYLOAD:processing_generation::VARCHAR=:generation_id);
            RETURN summary;
        END;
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
    IF (NOT IS_OBJECT(v_scope)) THEN
        RETURN OBJECT_CONSTRUCT('status','scope_mismatch','agent_invoked',FALSE);
    END IF;
    SELECT COUNT(*) INTO :v_matches FROM TABLE(FLATTEN(INPUT => :v_scope)) field
    WHERE field.KEY NOT IN ('project_id','sql_asset_id','sttm_id','publication_version_id',
                            'context_key','upload_request_id','processing_generation',
                            'scope_kind','precompute_id','semantic_hash')
       OR IS_NULL_VALUE(field.VALUE) OR NULLIF(TRIM(field.VALUE::VARCHAR),'') IS NULL;
    IF (v_matches > 0) THEN
        RETURN OBJECT_CONSTRUCT('status','scope_mismatch','agent_invoked',FALSE);
    END IF;
    IF (v_task='semantic_precomputation') THEN
        IF (v_precompute IS NULL OR v_context IS NULL OR v_semantic_hash IS NULL
            OR COALESCE(v_scope:scope_kind::VARCHAR,'') <> 'semantic_precomputation'
            OR ARRAY_SIZE(OBJECT_KEYS(v_scope))<>4 OR v_job IS NOT NULL OR v_asset IS NOT NULL) THEN
            RETURN OBJECT_CONSTRUCT('status','scope_mismatch','agent_invoked',FALSE);
        END IF;
        SELECT COUNT(*) INTO :v_matches FROM __STTM_METADATA_NAMESPACE__.VW_FIR_PRECOMPUTE_ELIGIBLE p
        WHERE p.PRECOMPUTE_ID=:v_precompute AND p.CONTEXT_KEY=:v_context AND p.SEMANTIC_HASH=:v_semantic_hash;
        IF (v_matches<>1) THEN
            RETURN OBJECT_CONSTRUCT('status','scope_prerequisite_missing','agent_invoked',FALSE);
        END IF;
    ELSEIF (v_precompute IS NOT NULL OR v_scope:scope_kind IS NOT NULL OR v_semantic_hash IS NOT NULL) THEN
        RETURN OBJECT_CONSTRUCT('status','scope_mismatch','agent_invoked',FALSE);
    END IF;
    IF (v_job IS NOT NULL) THEN
        SELECT COUNT(*), ANY_VALUE(job.WORK_SCOPE) INTO :v_matches, :v_durable_scope
        FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_LEARNING_JOBS job
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_LEARNING_WORK_ITEMS item
          ON item.LEARNING_JOB_ID=job.LEARNING_JOB_ID AND item.WORK_ITEM_TYPE='agent_semantic_enrichment'
        WHERE job.LEARNING_JOB_ID=:v_job AND job.STATUS='running'
          AND job.WORK_SCOPE IS NOT NULL AND item.PAYLOAD:work_scope=job.WORK_SCOPE
          AND job.WORK_SCOPE:project_id::VARCHAR=TO_VARCHAR(job.PROJECT_ID)
          AND (:v_asset IS NULL OR job.ASSET_ID=:v_asset);
        IF (v_matches <> 1) THEN
            RETURN OBJECT_CONSTRUCT('status','scope_prerequisite_missing','agent_invoked',FALSE,
                'errors',ARRAY_CONSTRUCT('Job requires durable WORK_SCOPE and matching work-item scope; repair or re-enqueue legacy jobs.'));
        END IF;
        SELECT COUNT(*) INTO :v_matches FROM TABLE(FLATTEN(INPUT => :v_scope)) supplied
        WHERE NOT EQUAL_NULL(supplied.VALUE, GET(:v_durable_scope, supplied.KEY));
        IF (v_matches <> 0) THEN
            RETURN OBJECT_CONSTRUCT('status','scope_mismatch','agent_invoked',FALSE);
        END IF;
        v_scope := v_durable_scope;
        v_project := NULLIF(TRIM(v_scope:project_id::VARCHAR),'');
        v_asset := NULLIF(TRIM(v_scope:sql_asset_id::VARCHAR),'');
        v_sttm := NULLIF(TRIM(v_scope:sttm_id::VARCHAR),'');
        v_publication := NULLIF(TRIM(v_scope:publication_version_id::VARCHAR),'');
        v_context := NULLIF(TRIM(v_scope:context_key::VARCHAR),'');
        v_upload := NULLIF(TRIM(v_scope:upload_request_id::VARCHAR),'');
        v_generation := NULLIF(TRIM(v_scope:processing_generation::VARCHAR),'');
    END IF;
    IF (v_job IS NOT NULL AND (v_project IS NULL OR (v_asset IS NULL AND (v_sttm IS NULL OR v_publication IS NULL)))) THEN
        RETURN OBJECT_CONSTRUCT('status','scope_prerequisite_missing','agent_invoked',FALSE);
    END IF;
    IF (v_job IS NULL AND v_options:priority_asset_id IS NOT NULL AND v_scope:sql_asset_id IS NOT NULL
        AND v_options:priority_asset_id::VARCHAR <> v_scope:sql_asset_id::VARCHAR) THEN
        RETURN OBJECT_CONSTRUCT('status','scope_mismatch','agent_invoked',FALSE);
    END IF;
    IF ((v_publication IS NOT NULL AND v_sttm IS NULL)
        OR (v_asset IS NULL AND (v_upload IS NOT NULL OR v_generation IS NOT NULL))
        OR (v_asset IS NOT NULL AND (v_upload IS NULL OR v_generation IS NULL OR v_publication IS NOT NULL))) THEN
        RETURN OBJECT_CONSTRUCT('status','scope_prerequisite_missing','agent_invoked',FALSE);
    END IF;
    IF (v_asset IS NOT NULL) THEN
        SELECT COUNT(*) INTO :v_matches
        FROM __STTM_METADATA_NAMESPACE__.TBL_SQL_UPLOAD_REQUESTS upload
        JOIN __STTM_METADATA_NAMESPACE__.TBL_WORKBENCH_CLIENT_SQL_ASSETS asset
          ON asset.SQL_ASSET_ID=upload.RESULT_PAYLOAD:asset_id::VARCHAR
         AND TO_VARCHAR(asset.PROJECT_ID)=upload.PROJECT_ID
        WHERE upload.REQUEST_ID=:v_upload AND upload.PROCESSING_ID=:v_generation
          AND upload.PROJECT_ID=:v_project AND asset.SQL_ASSET_ID=:v_asset
          AND upload.REQUEST_PAYLOAD:reuse_request_id IS NULL;
        IF (v_matches <> 1) THEN
            RETURN OBJECT_CONSTRUCT('status','scope_mismatch','agent_invoked',FALSE);
        END IF;
    END IF;
    IF (v_precompute IS NULL AND v_project IS NULL AND (v_task <> 'stream_triggered' OR ARRAY_SIZE(OBJECT_KEYS(v_scope)) > 0)) THEN
        RETURN OBJECT_CONSTRUCT('status','scope_missing','agent_invoked',FALSE);
    END IF;
    IF (v_precompute IS NULL AND (v_context IS NOT NULL OR v_sttm IS NOT NULL OR v_publication IS NOT NULL)) THEN
        SELECT COUNT(*) INTO :v_matches FROM __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
        WHERE TO_VARCHAR(f.PROJECT_ID)=:v_project
          AND (:v_sttm IS NULL OR TO_VARCHAR(f.STTM_ID)=:v_sttm)
          AND (:v_context IS NULL OR f.CONTEXT_KEY=:v_context)
          AND (:v_asset IS NULL OR f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR=:v_asset)
          AND (:v_publication IS NULL OR COALESCE(f.FEEDBACK_PAYLOAD:publication_version_id::VARCHAR,
                f.FEEDBACK_PAYLOAD:version_id::VARCHAR)=:v_publication);
        IF (v_matches=0) THEN
            RETURN OBJECT_CONSTRUCT('status','scope_mismatch','agent_invoked',FALSE);
        END IF;
    END IF;

    -- Scheduled work is restricted to one persisted project at a time.
    IF (v_project IS NULL AND v_precompute IS NULL) THEN
        SELECT MIN_BY(TO_VARCHAR(f.PROJECT_ID), f.CREATED_AT) INTO :v_project
        FROM __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_CONTEXT_EVIDENCE e
          ON e.EVIDENCE_CONTEXT_ID = f.EVIDENCE_CONTEXT_ID AND e.EVIDENCE_STATUS = 'ready'
        WHERE f.PROJECT_ID IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM __STTM_METADATA_NAMESPACE__.VW_FIR_VERIFIED_OUTCOMES resolved
                          WHERE resolved.FIR_RECORD_ID=f.FIR_RECORD_ID);
        IF (v_project IS NULL) THEN
            RETURN OBJECT_CONSTRUCT('status', 'no_work', 'agent_invoked', FALSE);
        END IF;
        v_scope := OBJECT_INSERT(v_scope, 'project_id', v_project, TRUE);
    END IF;

    IF (v_precompute IS NULL) THEN
    v_scope := OBJECT_CONSTRUCT('project_id',v_project,'sql_asset_id',v_asset,'sttm_id',v_sttm,
        'publication_version_id',v_publication,'context_key',v_context,
        'upload_request_id',v_upload,'processing_generation',v_generation);
    END IF;
    CALL scope_summary(:v_project, :v_sttm, :v_asset, :v_publication, :v_context, :v_upload, :v_generation) INTO :v_scope_summary;
    v_total_scope := v_scope_summary:total::NUMBER;
    v_remaining := v_scope_summary:remaining::NUMBER;
    IF (v_total_scope > 0 AND v_remaining = 0) THEN
        RETURN OBJECT_CONSTRUCT('status','success','agent_invoked',FALSE,
            'persisted_agent_outcomes_verified',TRUE,'scope_complete',TRUE,
            'total_evidence_count',v_total_scope,'remaining_evidence_count',0,
            'verified_evidence_count',v_total_scope,
            'outcome_kind', CASE WHEN v_scope_summary:drafts::NUMBER>0 THEN 'curation_draft'
                                 WHEN v_scope_summary:recommendations::NUMBER>0 THEN 'verified_reuse'
                                 WHEN v_scope_summary:inferences::NUMBER>0 THEN 'inference_only'
                                 ELSE 'verified_no_change' END,
            'verification_run_ids',v_scope_summary:run_ids,
            'active_recommendation_count',v_scope_summary:recommendations,
            'draft_recommendation_count',v_scope_summary:drafts,
            'new_inference_count',v_scope_summary:inferences);
    END IF;

    SELECT COALESCE(OBJECT_AGG(PROCESSING_STAGE, TO_VARIANT(ITEMS)), OBJECT_CONSTRUCT()) INTO :v_pending
    FROM (
        SELECT f.PROCESSING_STAGE, COUNT(*) AS ITEMS
        FROM __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_CONTEXT_EVIDENCE e
          ON e.EVIDENCE_CONTEXT_ID = f.EVIDENCE_CONTEXT_ID AND e.EVIDENCE_STATUS = 'ready'
        WHERE f.PROCESSING_STAGE IN ('pending', 'feedback_collected', 'inference_generated')
          AND TO_VARCHAR(f.PROJECT_ID) = :v_project
          AND (:v_sttm IS NULL OR TO_VARCHAR(f.STTM_ID) = :v_sttm)
          AND (:v_asset IS NULL OR f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR = :v_asset)
          AND (:v_context IS NULL OR f.CONTEXT_KEY=:v_context)
          AND (:v_publication IS NULL OR COALESCE(f.FEEDBACK_PAYLOAD:publication_version_id::VARCHAR,f.FEEDBACK_PAYLOAD:version_id::VARCHAR)=:v_publication)
          AND (:v_upload IS NULL OR f.FEEDBACK_PAYLOAD:upload_request_id::VARCHAR=:v_upload)
          AND (:v_generation IS NULL OR f.FEEDBACK_PAYLOAD:processing_generation::VARCHAR=:v_generation)
        GROUP BY f.PROCESSING_STAGE
    );
    SELECT COUNT(*) INTO :v_docs
    FROM __STTM_METADATA_NAMESPACE__.TBL_WORKBENCH_CLIENT_SQL_ASSETS a
    WHERE a.STATUS = 'active' AND TO_VARCHAR(a.PROJECT_ID)=:v_project
      AND (:v_asset IS NULL OR a.SQL_ASSET_ID = :v_asset)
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
    IF (v_task = 'stream_triggered' AND v_remaining = 0 AND v_docs = 0) THEN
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
        WHERE STATUS = 'running' AND (EXPIRES_AT IS NULL OR EXPIRES_AT <= CURRENT_TIMESTAMP());
        SELECT COALESCE(SUM(IFF(RUN_DATE = CURRENT_DATE(), REQUEST_COUNT, 0)), 0),
               COALESCE(SUM(IFF(RUN_DATE = CURRENT_DATE(), TOTAL_TOKENS, 0)), 0),
               COALESCE(COUNT_IF(STATUS = 'running'), 0)
        INTO :v_count_requests, :v_count_tokens, :v_active
        FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER
        WHERE RUN_DATE = CURRENT_DATE() OR STATUS = 'running';
        IF (v_active >= v_parallel OR v_count_requests >= v_requests OR v_count_tokens >= v_tokens OR v_count_tokens + v_reserve > v_tokens) THEN
            COMMIT;
            RETURN OBJECT_CONSTRUCT('status', IFF(v_active >= v_parallel, 'concurrency_limit', 'budget_exhausted'),
                                    'agent_invoked', FALSE);
        END IF;
        SELECT COUNT(*) INTO :v_matches FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_LEARNING_JOBS
        WHERE LEARNING_JOB_ID=:v_job AND WORK_SCOPE=:v_scope AND STATUS='running';
        IF (v_job IS NOT NULL AND v_matches<>1) THEN
            COMMIT;
            RETURN OBJECT_CONSTRUCT('status','scope_mismatch','agent_invoked',FALSE);
        END IF;
        INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER
            (RUN_ID, TRIGGER_REASON, ASSET_ID, STATUS, REQUEST_COUNT, TOTAL_TOKENS, METADATA, WORK_SCOPE, EXPIRES_AT)
        SELECT :v_run_id, :v_task, :v_asset, 'running', 1, :v_reserve,
               OBJECT_CONSTRUCT('learning_job_id', :v_job), :v_scope, DATEADD('minute',20,CURRENT_TIMESTAMP());
        INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_EVIDENCE
            (RUN_ID,FIR_RECORD_ID,PROJECT_ID,STTM_ID,SQL_ASSET_ID,PUBLICATION_VERSION_ID,
             UPLOAD_REQUEST_ID,PROCESSING_GENERATION,CONTEXT_KEY)
        SELECT :v_run_id, f.FIR_RECORD_ID, TO_VARCHAR(f.PROJECT_ID), TO_VARCHAR(f.STTM_ID),
               f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR,
               COALESCE(f.FEEDBACK_PAYLOAD:publication_version_id::VARCHAR, f.FEEDBACK_PAYLOAD:version_id::VARCHAR),
               f.FEEDBACK_PAYLOAD:upload_request_id::VARCHAR, f.FEEDBACK_PAYLOAD:processing_generation::VARCHAR, f.CONTEXT_KEY
        FROM __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_CONTEXT_EVIDENCE e
          ON e.EVIDENCE_CONTEXT_ID=f.EVIDENCE_CONTEXT_ID AND e.EVIDENCE_STATUS='ready'
        LEFT JOIN (SELECT DISTINCT REQUEST_ID,PROCESSING_ID,PROJECT_ID,RESULT_PAYLOAD:asset_id::VARCHAR AS SQL_ASSET_ID
                   FROM __STTM_METADATA_NAMESPACE__.TBL_SQL_UPLOAD_REQUESTS
                   WHERE REQUEST_PAYLOAD:reuse_request_id IS NULL) upload
          ON upload.REQUEST_ID=f.FEEDBACK_PAYLOAD:upload_request_id::VARCHAR
         AND upload.PROCESSING_ID=f.FEEDBACK_PAYLOAD:processing_generation::VARCHAR
         AND upload.PROJECT_ID=TO_VARCHAR(f.PROJECT_ID)
         AND upload.SQL_ASSET_ID=f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR
        WHERE TO_VARCHAR(f.PROJECT_ID)=:v_project
          AND (:v_sttm IS NULL OR TO_VARCHAR(f.STTM_ID)=:v_sttm)
          AND (:v_publication IS NULL OR COALESCE(f.FEEDBACK_PAYLOAD:publication_version_id::VARCHAR,
                 f.FEEDBACK_PAYLOAD:version_id::VARCHAR)=:v_publication)
          AND (:v_asset IS NULL OR f.FEEDBACK_PAYLOAD:sql_asset_id::VARCHAR=:v_asset)
          AND (:v_context IS NULL OR f.CONTEXT_KEY=:v_context)
          AND (:v_upload IS NULL OR f.FEEDBACK_PAYLOAD:upload_request_id::VARCHAR=:v_upload)
          AND (:v_generation IS NULL OR f.FEEDBACK_PAYLOAD:processing_generation::VARCHAR=:v_generation)
          AND (f.FEEDBACK_PAYLOAD:sql_asset_id IS NULL OR upload.REQUEST_ID IS NOT NULL)
          AND NOT EXISTS (
              SELECT 1 FROM __STTM_METADATA_NAMESPACE__.VW_FIR_VERIFIED_OUTCOMES resolved
              WHERE resolved.FIR_RECORD_ID=f.FIR_RECORD_ID
          )
          AND NOT EXISTS (
              SELECT 1 FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_EVIDENCE claimed
              JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER active_run
                ON active_run.RUN_ID=claimed.RUN_ID AND active_run.STATUS='running'
               AND active_run.COMPLETED_AT IS NULL AND active_run.EXPIRES_AT>CURRENT_TIMESTAMP()
              WHERE claimed.FIR_RECORD_ID=f.FIR_RECORD_ID
          )
        QUALIFY ROW_NUMBER() OVER (ORDER BY f.CREATED_AT, f.FIR_RECORD_ID) <= :v_batch;
        IF (v_precompute IS NOT NULL) THEN
            INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_PRECOMPUTE_RUN_EVIDENCE
                (RUN_ID,PRECOMPUTE_ID,FIR_RECORD_ID,EVIDENCE_CONTEXT_ID,CONTEXT_KEY,SEMANTIC_HASH)
            SELECT :v_run_id,p.PRECOMPUTE_ID,p.FIR_RECORD_ID,p.EVIDENCE_CONTEXT_ID,p.CONTEXT_KEY,p.SEMANTIC_HASH
            FROM __STTM_METADATA_NAMESPACE__.VW_FIR_PRECOMPUTE_ELIGIBLE p
            WHERE p.PRECOMPUTE_ID=:v_precompute AND p.CONTEXT_KEY=:v_context
              AND p.SEMANTIC_HASH=:v_semantic_hash AND p.STATUS='ready' AND p.ATTEMPT_COUNT<3
              AND NOT EXISTS (SELECT 1 FROM __STTM_METADATA_NAMESPACE__.VW_FIR_VERIFIED_OUTCOMES o
                              WHERE o.FIR_RECORD_ID=p.FIR_RECORD_ID)
              AND NOT EXISTS (SELECT 1 FROM __STTM_METADATA_NAMESPACE__.VW_FIR_ACTIVE_EVIDENCE busy
                              WHERE busy.FIR_RECORD_ID=p.FIR_RECORD_ID);
            UPDATE __STTM_METADATA_NAMESPACE__.TBL_FIR_PRECOMPUTE_CONTEXTS
            SET ATTEMPT_COUNT=ATTEMPT_COUNT+1
            WHERE PRECOMPUTE_ID=:v_precompute AND EXISTS (
                SELECT 1 FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_PRECOMPUTE_RUN_EVIDENCE a
                WHERE a.RUN_ID=:v_run_id AND a.PRECOMPUTE_ID=:v_precompute);
        END IF;
        SELECT COUNT(*) INTO :v_scope_count FROM __STTM_METADATA_NAMESPACE__.VW_FIR_ACTIVE_EVIDENCE WHERE RUN_ID=:v_run_id;
        IF (v_scope_count=0) THEN
            UPDATE __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER
            SET STATUS='no_work', COMPLETED_AT=CURRENT_TIMESTAMP(), REQUEST_COUNT=0, TOTAL_TOKENS=0
            WHERE RUN_ID=:v_run_id;
            COMMIT;
            RETURN OBJECT_CONSTRUCT('status', IFF(v_job IS NULL,'no_work','scope_pending'), 'agent_invoked',FALSE,
                'scope_complete',FALSE,'total_evidence_count',v_total_scope,
                'remaining_evidence_count',v_remaining);
        END IF;
        -- Prior learning is reusable only for the exact, completed evidence
        -- record in this admitted run. The server records the reuse itself.
        INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_OUTCOMES (RUN_ID,FIR_RECORD_ID,OUTCOME_KIND,OUTCOME_ID)
        SELECT :v_run_id, a.FIR_RECORD_ID, 'reused_recommendation', r.AGENT_RECOMMENDATION_ID
        FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_EVIDENCE a
        JOIN __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360 f ON f.FIR_RECORD_ID=a.FIR_RECORD_ID AND f.PROCESSING_STAGE='completed'
        JOIN __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_RECOMMENDATIONS r ON r.FIR_RECORD_ID=f.FIR_RECORD_ID AND r.STATUS='active'
        WHERE a.RUN_ID=:v_run_id AND r.APPLICABLE_PROJECTS[0]::VARCHAR=a.PROJECT_ID
          AND r.CREATED_AT <= :v_started
          AND EXISTS (SELECT 1 FROM __STTM_METADATA_NAMESPACE__.VW_FIR_SCOPED_EVIDENCE original
                      WHERE original.RUN_ID=r.AGENT_PAYLOAD:fir_run_id::VARCHAR
                        AND original.FIR_RECORD_ID=a.FIR_RECORD_ID)
        QUALIFY ROW_NUMBER() OVER (PARTITION BY a.FIR_RECORD_ID ORDER BY r.CREATED_AT DESC,r.AGENT_RECOMMENDATION_ID)=1;
        COMMIT;
        v_admitted := TRUE;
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
        IF (v_precompute IS NOT NULL) THEN
            v_message := OBJECT_INSERT(v_message,'instructions',
                'Semantic precomputation: pass fir_run_id to all six tools. ReadPendingFIR exposes one exact context; retry inference_generated stage if pending is empty. ReadSemanticEvidence returns the pinned registry snapshot, not latest data. Do not read documents or project knowledge. Never invent a project. Store only Q1/Q2/Q3/Q5/Q6/Q7 inferences and evidence-backed Q8/Q9 recommendations; Q4/Q10 require user feedback. Copy the returned context key and readable evidence IDs exactly. Recommendations remain curation drafts until separately reviewed. A valid inference-only result is allowed. Use RecordNoChange only for an existing inference for this exact evidence.',TRUE);
        END IF;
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

    -- Close the token before reconciliation; valid committed receipts survive closure.
    UPDATE __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER
    SET STATUS=IFF(EXPIRES_AT>CURRENT_TIMESTAMP(),:v_status,'expired'), COMPLETED_AT=CURRENT_TIMESTAMP()
    WHERE RUN_ID=:v_run_id AND STATUS='running';
    SELECT STATUS INTO :v_status FROM __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER WHERE RUN_ID=:v_run_id;
    IF (v_status <> 'success') THEN
        v_errors := ARRAY_APPEND(v_errors,'Invocation failed, expired or closed.');
    END IF;
    SELECT COALESCE(SUM(VALUE:input_tokens:total::NUMBER), 0),
           COALESCE(SUM(VALUE:output_tokens:total::NUMBER), 0)
    INTO :v_input, :v_output
    FROM TABLE(FLATTEN(INPUT => GET_PATH(:v_response, 'metadata.usage.tokens_consumed')));
    SELECT COUNT(DISTINCT FIR_RECORD_ID) INTO :v_proven_count
    FROM __STTM_METADATA_NAMESPACE__.VW_FIR_VERIFIED_OUTCOMES WHERE RUN_ID=:v_run_id;
    IF (v_status = 'success') THEN
        IF (v_proven_count <> v_scope_count) THEN
            v_status := 'agent_error';
            v_errors := ARRAY_CONSTRUCT('FIR did not persist a verified terminal outcome for every admitted evidence record.');
        END IF;
    END IF;
    -- Reconcile individual durable successes even when another tool failed.
    -- Retrying the job must not regenerate already committed learning.
    UPDATE __STTM_METADATA_NAMESPACE__.TBL_AGENT_FIR_360
    SET PROCESSING_STAGE='completed', UPDATED_AT=CURRENT_TIMESTAMP()
    WHERE FIR_RECORD_ID IN (
        SELECT FIR_RECORD_ID FROM __STTM_METADATA_NAMESPACE__.VW_FIR_VERIFIED_OUTCOMES WHERE RUN_ID=:v_run_id
    );
    CALL scope_summary(:v_project, :v_sttm, :v_asset, :v_publication, :v_context, :v_upload, :v_generation) INTO :v_scope_summary;
    v_total_scope := v_scope_summary:total::NUMBER;
    v_remaining := v_scope_summary:remaining::NUMBER;
    v_recommendation_count := v_scope_summary:recommendations::NUMBER;
    v_new_count := v_scope_summary:new_recommendations::NUMBER;
    v_drafts := v_scope_summary:drafts::NUMBER;
    v_inferences := v_scope_summary:inferences::NUMBER;
    v_input := COALESCE(v_response:usage:input_tokens::NUMBER, v_response:usage:prompt_tokens::NUMBER, v_input);
    v_output := COALESCE(v_response:usage:output_tokens::NUMBER, v_response:usage:completion_tokens::NUMBER, v_output);
    v_total := COALESCE(v_response:usage:total_tokens::NUMBER, NULLIF(v_input + v_output, 0), v_reserve);
    SELECT COUNT(*) INTO :v_tools FROM TABLE(FLATTEN(INPUT => GET(:v_response, 'content')))
    WHERE VALUE:type::VARCHAR IN ('tool_use', 'tool_result');
    UPDATE __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER
    SET STATUS=:v_status, INPUT_TOKENS = :v_input, OUTPUT_TOKENS = :v_output, TOTAL_TOKENS = :v_total,
        METADATA = OBJECT_CONSTRUCT('runner', 'data_agent_run',
            'learning_job_id', :v_job, 'scope_complete', :v_status='success' AND :v_total_scope>0 AND :v_remaining=0,
            'remaining_evidence_count', :v_remaining, 'errors', :v_errors)
    WHERE RUN_ID = :v_run_id;
    INSERT INTO __STTM_METADATA_NAMESPACE__.TBL_FIR_RUN_OBSERVABILITY (
        RUN_ID, TRIGGER_REASON, PROJECT_ID, ASSET_ID, AGENT_NAME, TOOL_NAME, STATUS,
        TARGET_ROW_COUNT, AGENT_REQUEST_COUNT, INPUT_TOKENS, OUTPUT_TOKENS, TOTAL_TOKENS,
        TOOL_CALL_COUNT, DURATION_MS, RESULT_VALIDATION_STATUS, STARTED_AT, COMPLETED_AT, METADATA
    ) SELECT :v_run_id, :v_task, :v_project, :v_asset, 'AGT_FIR_SYSTEM', 'DATA_AGENT_RUN', :v_status,
        COALESCE(GET(:v_options, 'target_row_count')::NUMBER, 0), 1, :v_input, :v_output, :v_total,
        :v_tools, DATEDIFF('millisecond', :v_started, CURRENT_TIMESTAMP()), IFF(:v_status='success','persisted_outcomes_verified','agent_response_unverified'),
        :v_started, CURRENT_TIMESTAMP(), OBJECT_CONSTRUCT('work_scope', :v_scope, 'error_summary', ARRAY_TO_STRING(:v_errors, '; '));
    -- Remove even budget-free exhausted/racing attempts from eligibility.
    UPDATE __STTM_METADATA_NAMESPACE__.TBL_FIR_PRECOMPUTE_CONTEXTS
    SET STATUS=IFF(:v_status='success' AND :v_total_scope=1 AND :v_remaining=0,
                   'completed',IFF(ATTEMPT_COUNT>=3,'exhausted','ready'))
    WHERE PRECOMPUTE_ID=:v_precompute;
    RETURN OBJECT_CONSTRUCT('status', v_status, 'agent_invoked', v_called,
                            'observability_run_id', v_run_id, 'errors', v_errors,
                            'persisted_agent_outcomes_verified', v_status='success',
                            'outcome_kind', IFF(v_status='success',
                                CASE WHEN v_drafts>0 THEN 'curation_draft'
                                     WHEN v_new_count>0 THEN 'persisted_learning'
                                     WHEN v_recommendation_count>0 THEN 'verified_reuse'
                                     WHEN v_inferences>0 THEN 'inference_only'
                                     ELSE 'verified_no_change' END,NULL),
                            'scope_complete', v_status='success' AND v_total_scope>0 AND v_remaining=0,
                            'total_evidence_count', v_total_scope,
                            'remaining_evidence_count', v_remaining,
                            'verified_evidence_count', v_total_scope-v_remaining,
                            'batch_verified_evidence_count', v_proven_count,
                            'verification_run_ids', v_scope_summary:run_ids,
                            'active_recommendation_count', v_recommendation_count,
                            'draft_recommendation_count', v_drafts,
                            'new_inference_count', v_inferences,
                            'context_built', OBJECT_CONSTRUCT('pending_counts', v_pending, 'unprocessed_document_count', v_docs));
EXCEPTION WHEN OTHER THEN
    IF (v_admitted) THEN
        UPDATE __STTM_METADATA_NAMESPACE__.TBL_FIR_AGENT_BUDGET_LEDGER
        SET STATUS='failed', COMPLETED_AT=CURRENT_TIMESTAMP()
        WHERE RUN_ID=:v_run_id AND STATUS='running';
    END IF;
    RETURN OBJECT_CONSTRUCT('status','failed','agent_invoked',v_called,'errors',ARRAY_CONSTRUCT(SQLERRM));
END;
$$;
