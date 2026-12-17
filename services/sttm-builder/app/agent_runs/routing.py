"""Server-owned queue routing; request/page context never grants local execution."""
from __future__ import annotations

from dataclasses import dataclass

from app.agent_runs.models import AgentActor


@dataclass(frozen=True)
class LocalRunScope:
    route_id: str
    app_user_id: str
    tenant_id: str
    snowflake_username: str
    effective_role: str

    def matches(self, actor: AgentActor) -> bool:
        return (
            actor.auth_source == "local_dev"
            and actor.local_route_id == self.route_id
            and actor.actor_type == "user"
            and actor.delegation_ref is None
            and actor.app_user_id == self.app_user_id
            and actor.tenant_id == self.tenant_id
            and actor.snowflake_username == self.snowflake_username
            and actor.effective_role == self.effective_role
        )


def local_run_scope(settings) -> LocalRunScope | None:
    if not getattr(settings, "local_dev_auth_enabled", False):
        return None
    if (getattr(settings, "local_dev_bypass_metadata", True)
            or getattr(settings, "uses_custom_oauth", False)
            or not getattr(settings, "spcs_execute_as_caller_enabled", False)
            or getattr(settings, "app_env", "") != "local"):
        raise PermissionError("Local Deep runs require non-bypass direct authentication in APP_ENV=local")
    values = [str(getattr(settings, name, "") or "").strip() for name in (
        "local_deep_route_id", "local_deep_app_user_id", "local_deep_tenant_id",
        "snowflake_user", "snowflake_role",
    )]
    if not all(values):
        raise PermissionError("Local Deep runs require a configured route, owner, tenant, Snowflake user and role")
    return LocalRunScope(*values)


def is_local_actor(actor: AgentActor) -> bool:
    return actor.auth_source == "local_dev" or actor.local_route_id is not None


def can_claim_actor(actor: AgentActor, scope: LocalRunScope | None) -> bool:
    return scope.matches(actor) if scope else not is_local_actor(actor)


def claim_route_sql(alias: str, scope: LocalRunScope | None) -> tuple[str, list[str]]:
    # Only internal aliases reach this function. JSON null and absent fields
    # both map to SQL NULL through AS_VARCHAR (legacy runs have neither field).
    actor = f"{alias}.RUN_PAYLOAD:actor"
    if scope is None:
        return (
            f"COALESCE(AS_VARCHAR({actor}:auth_source), '') <> 'local_dev' "
            f"AND COALESCE(IS_NULL_VALUE({actor}:local_route_id), TRUE)", []
        )
    return (
        f"AS_VARCHAR({actor}:auth_source) = 'local_dev' "
        f"AND AS_VARCHAR({actor}:local_route_id) = ? "
        f"AND AS_VARCHAR({actor}:actor_type) = 'user' "
        f"AND COALESCE(IS_NULL_VALUE({actor}:delegation_ref), TRUE) "
        f"AND {alias}.ACTOR_USER_ID = ? AND {alias}.TENANT_ID = ? "
        f"AND AS_VARCHAR({actor}:app_user_id) = ? AND AS_VARCHAR({actor}:tenant_id) = ? "
        f"AND AS_VARCHAR({actor}:snowflake_username) = ? "
        f"AND AS_VARCHAR({actor}:effective_role) = ?",
        [scope.route_id, scope.app_user_id, scope.tenant_id, scope.app_user_id,
         scope.tenant_id, scope.snowflake_username, scope.effective_role],
    )


def revalidate_local_actor(actor: AgentActor, settings, scope: LocalRunScope) -> None:
    """Bypass neither the principal cache nor metadata authorization accidentally."""
    from app.auth.persona.resolver import resolve_and_upsert

    if not scope.matches(actor):
        raise PermissionError("The authenticated actor is outside this local Deep route")
    # Resolve afresh using only server-configured direct credentials, not
    # request headers, cached persona decisions, or a supplied delegation.
    principal = resolve_and_upsert({
        "snowflake_user": settings.snowflake_user,
        "email": settings.local_dev_effective_email,
        "snowflake_user_token": "",
        "snowflake_role": settings.snowflake_role,
        "oauth_session_id": None,
    }, settings)
    if (principal.auth_source != "local_dev" or not principal.permissions.can_edit
            or str(principal.user_id) != scope.app_user_id
            or str(getattr(principal, "tenant_id", None) or "default") != scope.tenant_id
            or principal.snowflake_user != scope.snowflake_username
            or principal.snowflake_role != scope.effective_role
            or principal.oauth_session_id):
        raise PermissionError("Fresh Snowflake identity and persona do not match this local Deep route")
