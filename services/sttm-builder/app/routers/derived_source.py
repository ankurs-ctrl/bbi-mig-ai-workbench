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
        from app.core.query_scope_contract import bind_existing_cte_definitions
        bind_existing_cte_definitions(result, [source.model_dump() for source in body.existing_derived_sources], body.sql)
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
