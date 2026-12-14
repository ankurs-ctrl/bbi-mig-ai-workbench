from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.deps import (
    get_derived_source_execution_service,
    get_derived_source_service,
)
from app.core.derived_source import DerivedSourceService
from app.schema.contracts import ApiRequestEnvelope, ApiResponseEnvelope, build_response_envelope
from app.schema.derived_source import (
    DerivedSourceDefinition,
    DerivedSourceParseRequest,
    DerivedSourceRenderRequest,
    DerivedSourceRecord,
    DerivedSourceValidateRequest,
    DerivedSourceValidateResponse,
)

router = APIRouter(prefix="/derived-sources", tags=["Derived Sources"])


@router.post("/parse")
def parse_derived_source(body: DerivedSourceParseRequest):
    """Parse only; never validate by executing user SQL or persisting a source."""
    from app.core.sql_parser import parse_sql_document
    from app.core.exceptions import AppValidationError
    try:
        DerivedSourceService._validate_select_only(body.sql)
        result = parse_sql_document(body.sql).to_dict()
        # Match only an outer generated envelope whose complete body equals the
        # existing source. A name match alone cannot authorize identity reuse.
        from sqlglot import exp, parse_one
        statement = parse_one(body.sql, read='snowflake')
        outer_definitions = {
            item.alias: item for item in (statement.args.get('with_').expressions if statement.args.get('with_') else [])
            if isinstance(item, exp.CTE) and not item.args['alias'].args.get('columns')
            and not item.args['alias'].this.args.get('quoted')
        }
        outer = [scope for scope in result.get('query_scopes', []) if not scope.get('parent_scope_id')]
        selected_scopes = {str(relation.get('source_scope_id')) for scope in outer
                           for relation in scope.get('relations', [])}
        for cte in result.get('ctes', []):
            if str(cte.get('scope_id')) not in selected_scopes or cte.get('name') not in outer_definitions:
                continue
            matches = []
            for descriptor in body.existing_derived_sources:
                source = descriptor.model_dump()
                if cte.get('name') != source.get('alias') or not source.get('sql_text'):
                    continue
                try:
                    definition = parse_one(cte['definition_sql'], read='snowflake')
                    previous = parse_one(source['sql_text'], read='snowflake')
                    if definition.sql(dialect='snowflake', comments=False) == previous.sql(dialect='snowflake', comments=False):
                        matches.append(source)
                except Exception:
                    continue
            if len(matches) == 1:
                cte['existing_relation_id'] = matches[0].get('relation_id')
        return result
    except (AppValidationError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/render")
def render_derived_source(body: DerivedSourceRenderRequest):
    from app.core.query_scope_contract import replace_scope_definition
    from app.core.exceptions import AppValidationError
    try:
        DerivedSourceService._validate_select_only(body.sql)
        DerivedSourceService._validate_select_only(body.definition_sql)
        return {"sql_text": replace_scope_definition(body.sql, body.scope_id, body.definition_sql, body.expected_definition_hash)}
    except (AppValidationError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("", response_model=ApiResponseEnvelope[list[DerivedSourceRecord]])
def list_derived_sources(
    request: Request,
    service: Annotated[DerivedSourceService, Depends(get_derived_source_service)],
    project_id: str | None = Query(None, max_length=100),
) -> ApiResponseEnvelope[list[DerivedSourceRecord]]:
    return build_response_envelope(
        operation="derived_source.list",
        request=request,
        data=service.list_sources(project_id=project_id),
    )


@router.post("/validate", response_model=ApiResponseEnvelope[DerivedSourceValidateResponse])
def validate_derived_source_sql(
    body: ApiRequestEnvelope[DerivedSourceValidateRequest] | DerivedSourceValidateRequest,
    request: Request,
    service: Annotated[
        DerivedSourceService,
        Depends(get_derived_source_execution_service),
    ],
) -> ApiResponseEnvelope[DerivedSourceValidateResponse]:
    if isinstance(body, DerivedSourceValidateRequest):
        payload = body
        request_id = None
        actor = None
        context: dict[str, object] = {}
        warnings = []
        meta: dict[str, object] = {}
    else:
        payload = body.data
        request_id = body.request_id
        actor = body.actor
        context = body.context
        warnings = body.warnings
        meta = body.meta

    return build_response_envelope(
        operation="derived_source.validate",
        request=request,
        request_id=request_id,
        actor=actor,
        context=context,
        warnings=warnings,
        meta=meta,
        data=service.validate_sql(payload),
    )


@router.post("", response_model=ApiResponseEnvelope[DerivedSourceRecord])
def save_derived_source(
    body: ApiRequestEnvelope[DerivedSourceDefinition] | DerivedSourceDefinition,
    request: Request,
    service: Annotated[
        DerivedSourceService,
        Depends(get_derived_source_execution_service),
    ],
) -> ApiResponseEnvelope[DerivedSourceRecord]:
    if isinstance(body, DerivedSourceDefinition):
        payload = body
        request_id = None
        actor = None
        context: dict[str, object] = {}
        warnings = []
        meta: dict[str, object] = {}
    else:
        payload = body.data
        request_id = body.request_id
        actor = body.actor
        context = body.context
        warnings = body.warnings
        meta = body.meta

    return build_response_envelope(
        operation="derived_source.save",
        request=request,
        request_id=request_id,
        actor=actor,
        context=context,
        warnings=warnings,
        meta=meta,
        data=service.save_source(payload),
    )
