"""DEV-only destination, parallel-v1 runtime and bounded readiness gates.

No Snowflake call occurs unless --live-preflight or --wait-ready is explicit.
Errors intentionally name fields, never their potentially sensitive values.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import yaml

from render_spcs_spec import DEEP_RUNTIME_DEFAULTS

ROOT = Path(__file__).resolve().parents[1]
DB = "FFP_HDP_DLAB_DB_DEV"
SCHEMA = "SCH_STTM_METADATA"
PREFIX = f"{DB}.{SCHEMA}."
ROLE = "FFP_HDP_DLAB_DB_DEPLOY_ROLE_DEV"
WAREHOUSE = "FFP_HDP_DLAB_DB_ADHOC_XS_WH_DEV"
HOST = "mhsuejt-gd01711.snowflakecomputing.com"
REGISTRY = "mhsuejt-gd01711.registry.snowflakecomputing.com"
# Pin the configuration slices and deployment behavior reviewed with this gate.
DEPLOYER_BLOB = "d246ac67215856433a5bddd321aa41ceb5e8f6f2"
# Exact 7a3fd4e scan contract, used only for DEV inventory validation.
DEV_SCAN_SPEC = ROOT / "scripts/agent_spec_automap_scan.dev.yaml"
DEV_SCAN_BLOB = "afe494d8da11a8af6fd55f127b74ac36732b63ab"
BACKEND_CONTAINERS = {"sttm-builder", "automap-worker"}
DEEP_CAPACITY_SCOPES = ["account:{account}", "tenant:{account}:{tenant}",
                        "role:{account}:{role}", "project:{account}:{tenant}:{project}"]
DEEP_CAPACITY_JSON = {
    "MIGRATION_AGENT_CAPACITY_SCOPES": DEEP_CAPACITY_SCOPES,
    "MIGRATION_AGENT_CAPACITY_LIMITS": {scope: 1 for scope in DEEP_CAPACITY_SCOPES},
}
# DEV web backend only; shared renderer defaults and the AutoMap worker stay disabled.
DEEP_OVERRIDES = {
    "MIGRATION_AGENT_ENABLED": "true", "MIGRATION_AGENT_TRUE_RESUME_V1": "true",
    "MIGRATION_AGENT_HOST_TERMINALIZATION_V1": "true", "MIGRATION_AGENT_TOOL_GOVERNANCE_V1": "true",
    "ASSISTANT_UNIFIED_HISTORY_V1": "true", "ASSISTANT_INTENT_ROUTING_V1": "true",
    "MIGRATION_AGENT_MODEL_LIGHT": "claude-haiku-4-5",
    "MIGRATION_AGENT_MODEL_MEDIUM": "claude-sonnet-4-5",
    "MIGRATION_AGENT_MODEL_HIGH": "claude-sonnet-4-5",
    "MIGRATION_AGENT_MAX_CONCURRENCY": "1", "MIGRATION_AGENT_MAX_COMPLETION_TOKENS": "16384",
    "MIGRATION_AGENT_WAKE_PORT": "0",
    **{key: json.dumps(value, separators=(",", ":")) for key, value in DEEP_CAPACITY_JSON.items()},
}
DEEP_WEB_RUNTIME = {**DEEP_RUNTIME_DEFAULTS, **DEEP_OVERRIDES}
EXPECTED = {
    "SNOWFLAKE_ACCOUNT": "MHSUEJT-GD01711",
    "SNOWFLAKE_USER": "FFP_HDP_AI_ML_NON_PROD_01",
    "SNOWFLAKE_AUTHENTICATOR": "SNOWFLAKE_JWT",
    "SNOWFLAKE_CONNECTION": "client-spcsv1",
    "SNOWFLAKE_DATABASE": DB, "SNOWFLAKE_SCHEMA": SCHEMA,
    "SNOWFLAKE_ROLE": ROLE, "SNOWFLAKE_REGISTRY_HOST": REGISTRY,
    "SNOWFLAKE_REST_HOST": HOST,
    "SNOWFLAKE_IMAGE_REPOSITORY": "AI_WORKBENCH_DEV_IMAGES",
    "SNOWFLAKE_COMPUTE_POOL": "WORKBENCH_COMPUTE_POOL_DEV",
    "AUTO_MAPPING_COMPUTE_POOL": "WORKBENCH_COMPUTE_POOL_DEV",
    "WEBAPP_SERVICE_NAME": "AI_WORKBENCH_OKTA_WEBAPP_DEV_V4",
    "AUTO_MAPPING_SERVICE_NAME": "WORKBENCH_AUTOMAP_DEV",
    "SNOWFLAKE_EGRESS_INTEGRATION": "AI_WORKBENCH_EGRESS_INTEGRATION",
    "SNOWFLAKE_SEMANTIC_VIEWS_DATABASE": DB,
    "SNOWFLAKE_SEMANTIC_VIEWS_SCHEMA": "SCH_STTM_MCP",
    "SNOWFLAKE_SEMANTIC_TABLE_VIEWS_TABLE": "SEM_TABLE_REGISTRY",
    "SNOWFLAKE_SEMANTIC_COLUMN_VIEWS_TABLE": "SEM_COLUMN_REGISTRY",
    "SNOWFLAKE_SEMANTIC_NATIVE_VIEWS_TABLE": "SEM_NATIVE_VIEWS",
    "SNOWFLAKE_OAUTH_AUTHORIZE_URL": f"https://MHSUEJT-GD01711.snowflakecomputing.com/oauth/authorize",
    "SNOWFLAKE_OAUTH_TOKEN_URL": f"https://MHSUEJT-GD01711.snowflakecomputing.com/oauth/token-request",
    "SNOWFLAKE_OAUTH_SCOPE": f"session:role:{ROLE}",
    "SNOWFLAKE_OAUTH_REDIRECT_URI": "https://btaiwql-mhsuejt-gd01711.snowflakecomputing.app/api/v1/auth/callback",
    "SNOWFLAKE_OAUTH_CLIENT_SECRET_OBJECT": "FFP_HDP_OPS_DB_DEV.SCH_HDP_ADMIN.STTM_BUILDER_OAUTH_CLIENT_CREDENTIALS",
    "SNOWFLAKE_OAUTH_SESSION_SECRET_OBJECT": "FFP_HDP_OPS_DB_DEV.SCH_HDP_ADMIN.STTM_BUILDER_OAUTH_SESSION_KEYS",
    "APP_ROLE_ADMIN": ROLE, "APP_ROLE_PUBLISHER": "FFP_HDP_DLAB_DB_READ_ROLE_DEV",
    "APP_ROLE_VIEWER": "PUBLIC", "AUTH_MODE": "custom_oauth",
    "AUTH_SESSION_COOKIE_SECURE": "true", "SPCS_EXECUTE_AS_CALLER_ENABLED": "true",
    "SPCS_ENABLE_CUSTOM_CREDENTIALS": "true",
    "CORS_ALLOWED_ORIGINS": "https://MHSUEJT-GD01711.snowflakecomputing.com/",
    "CRM_TARGET_DATABASE": DB, "CRM_TARGET_SCHEMA": "SCH_EVERNEST_TARGET",
    "AUTO_MAPPING_ENDPOINT_NAME": "api", "AUTO_MAPPING_SERVICE_URL": "",
    "DEV_RUNTIME_MODE": "parallel_v1", "AUTOMAP_USE_DURABLE_V2": "false",
    "PUBLICATION_RECOVERY_ENABLED": "false", "COCO_SIDECAR_ENABLED": "false",
    "INSTALL_CORTEX_CLI": "0", "APPLY_CALLER_GRANTS": "false",
    "PRESERVE_SEMANTIC_REGISTRY": "true", "VERIFY_SEMANTIC_REGISTRY": "true",
    "FIR_TASK_POLICY": "preserve",
    "WEB_SERVICE_MIN_INSTANCES": "1", "WEB_SERVICE_MAX_INSTANCES": "1",
    "AUTO_MAPPING_SERVICE_MIN_INSTANCES": "2", "AUTO_MAPPING_SERVICE_MAX_INSTANCES": "2",
}
for key in ("SNOWFLAKE_WAREHOUSE", "SNOWFLAKE_CONTROL_WAREHOUSE", "SNOWFLAKE_AGENT_WAREHOUSE",
            "SNOWFLAKE_EXECUTION_WAREHOUSE", "AUTO_MAPPING_WAREHOUSE"):
    EXPECTED[key] = WAREHOUSE
PROFILE = ROOT / "infra/snowflake/env/parallel.dev.json"
RUNTIME = {
    "AUTOMAP_DURABLE_RUNS_V2": "false", "AUTOMAP_PARALLEL_CONTEXT_V1": "true",
    "AUTOMAP_FAST_PATH_V1": "false", "SNOWFLAKE_WRITE_LEASE_POOL_V1": "true",
    "AUTO_MAP_PIPELINE_V2": "true", "AUTOMAP_CONTEXT_RETRIEVAL_V1": "true",
    "AUTOMAP_CONTEXT_BATCH_COUNT": "4",
    "AUTO_MAPPING_WORKER_MAX_CONCURRENCY": "2", "AUTO_MAPPING_PROXY_MAX_IN_FLIGHT": "2",
    "AUTO_MAPPING_PROXY_BATCH_SIZE": "16",
    "AUTOMAP_PARALLEL_TEST_AGENT": PREFIX + "AGT_AUTOMAP_SCAN_DEV_TEST",
    "AUTOMAP_PARALLEL_PERMIT_TABLE_FQN": PREFIX + "TBL_AUTOMAP_CALL_ADMISSION_DEV_TEST",
    "AUTOMAP_PARALLEL_ARCHIVE_TABLE_FQN": PREFIX + "TBL_AUTOMAP_CONTEXT_ARCHIVE_DEV_TEST",
    "AUTOMAP_PARALLEL_ACCOUNT_NAMESPACE": "MHSUEJT.GD01711",
    "AUTOMAP_PARALLEL_POOL_EPOCH": "b84e9707-12a3-4aa6-b841-5a1da77e85c8",
    "AUTOMAP_PARALLEL_POOL_CAPACITY": "2", "AUTOMAP_PARALLEL_MAX_WORKERS": "2",
    "AUTOMAP_PARALLEL_MAX_CALLS": "32", "AUTOMAP_PARALLEL_MAX_REDUCTION_ROUNDS": "16",
}
# Only these code-known defaults may stand in for absent mode switches.
# app/core/config.py and render_spcs_spec.PARALLEL_DEFAULTS agree on these.
ABSENT_MODE_DEFAULTS = {
    "AUTOMAP_DURABLE_RUNS_V2": "false", "AUTOMAP_FAST_PATH_V1": "false",
    "AUTOMAP_FAST_PROJECT_IDS": "", "AUTOMAP_FAST_CANARY_REVISION": "",
}
EXPECTED.update(RUNTIME)
EXPECTED.update(DEEP_OVERRIDES)
EXPECTED["AUTOMAP_FAST_PROJECT_IDS"] = ""
EXPECTED["TABLE_SELECTION_CACHE_SECONDS"] = "3600"
AGENTS = {
    "SNOWFLAKE_STTM_BUILDER_AGENT": PREFIX + "AGT_STTM_BUILDER",
    "SNOWFLAKE_SOURCE_MAPPING_AGENT": PREFIX + "AGT_SOURCE_MAPPING",
    "SNOWFLAKE_SEMANTIC_MODEL_AGENT": DB + ".SCH_STTM_MCP.AGT_SEMANTIC_MODEL_V2",
    "SNOWFLAKE_DBT_CONVERSION_AGENT": PREFIX + "AGT_DBT_CONVERSION",
    "SNOWFLAKE_TEST_CASE_GENERATION_AGENT": PREFIX + "AGT_DBT_TEST_GENERATION",
    "SNOWFLAKE_WORKBENCH_CONVERSATION_AGENT": PREFIX + "AGT_WORKBENCH_CONVERSATION_AGENT",
}
EXPECTED.update(AGENTS)
SERVICES = {"webapp": (EXPECTED["WEBAPP_SERVICE_NAME"], 1),
            "automap-worker": (EXPECTED["AUTO_MAPPING_SERVICE_NAME"], 2)}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_capacity_json(key, value):
    def unique_object(pairs):
        result = {}
        for name, item in pairs:
            require(name not in result, "Duplicate DEV capacity JSON key (values withheld)")
            result[name] = item
        return result

    require(isinstance(value, str), "Invalid DEV capacity JSON (values withheld)")
    try:
        parsed = json.loads(value, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise ValueError("Invalid DEV capacity JSON (values withheld)") from None
    expected = DEEP_CAPACITY_JSON[key]
    require(type(parsed) is type(expected) and parsed == expected,
            "Unreviewed DEV capacity JSON (values withheld)")
    if isinstance(parsed, dict):
        require(all(type(limit) is int for limit in parsed.values()),
                "DEV capacity limits must be integers (values withheld)")


def load_env(path):
    result = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        require(line == line.strip(), "DEV assignments must not have surrounding whitespace")
        match = re.fullmatch(r"([A-Z][A-Z0-9_]*)=(.*)", line)
        require(match is not None, "Malformed DEV env assignment")
        key, value = match.groups()
        require(key not in result, "Duplicate DEV env field: " + key)
        # Only the two pinned capacity fields may contain JSON double quotes.
        if key in DEEP_CAPACITY_JSON:
            require(not any(char in value for char in "'`$\\\r\n"), "Unsafe DEV env field: " + key)
            validate_capacity_json(key, value)
        else:
            require(not any(char in value for char in "\"'`$\\\r\n"), "Unsafe DEV env field: " + key)
        result[key] = value
    return result


def validate_config(cfg):
    from render_spcs_spec import PARALLEL_FIELDS, validate_parallel_settings
    templates = list((ROOT / "infra/snowflake/service-specs").glob("*.yaml.tmpl"))
    fields = set(EXPECTED) | set(PARALLEL_FIELDS)
    for path in templates:
        fields.update(re.findall(r"\$\{([A-Z][A-Z0-9_]*)\}", path.read_text(encoding="utf-8")))
    fields.update({"SNOWFLAKE_PROJECT_ATTRIBUTES_TABLE", "SNOWFLAKE_OAUTH_CLIENT_SECRET_OBJECT",
                   "SNOWFLAKE_OAUTH_SESSION_SECRET_OBJECT"})
    for prefix in ("WEB", "AUTO_MAPPING"):
        fields.update(prefix + "_COMPUTE_POOL_" + suffix for suffix in
                      ("MIN_NODES", "MAX_NODES", "INSTANCE_FAMILY", "AUTO_SUSPEND_SECONDS"))
    forbidden = {"AUTH_SESSION_SECRET", "AUTH_SESSION_ENCRYPTION_KEY", "SNOWFLAKE_OAUTH_SECRET_MAPPINGS",
                 "SNOWFLAKE_PASSWORD", "SNOWFLAKE_TOKEN", "SNOWFLAKE_PRIVATE_KEY_FILE",
                 "SNOWFLAKE_OAUTH_CLIENT_ID", "SNOWFLAKE_OAUTH_CLIENT_SECRET",
                 "AUTOMAP_DEPLOY_PROFILE_FILE", "PUBLICATION_RECOVERY_ROLE", "DEEP_AGENT_RUNTIME_ENV"}
    for key, value in cfg.items():
        require(key in fields and key not in forbidden, "Unreviewed DEV config field: " + key)
        require(not re.search(r"(?:UAT|PROD)(?:[_.-]|$)", value.replace("NON_PROD_01", ""), re.I),
                "Non-DEV reference in " + key)
        if key.endswith(("_TABLE", "_STAGE", "_PROCEDURE", "_SEARCH_SERVICE")) or key == "USERS_TABLE":
            require(bool(re.fullmatch(r"[A-Z_][A-Z0-9_]*", value)) or
                    bool(re.fullmatch(re.escape(PREFIX) + r"[A-Z_][A-Z0-9_]*", value)),
                    "Non-DEV object in " + key)
        if key.endswith(("_DATABASE", "_SCHEMA", "_HOST", "_URL", "_URI", "_AGENT", "_FQN", "_INTEGRATION")):
            require(key in EXPECTED or (key.endswith("_FQN") and not value), "Unreviewed nested destination: " + key)
        if key.endswith("_WAREHOUSE"):
            require(value in ("", WAREHOUSE), "Non-DEV warehouse in " + key)
    for key, expected in EXPECTED.items():
        if key in DEEP_CAPACITY_JSON:
            validate_capacity_json(key, cfg.get(key))
        require(cfg.get(key) == expected, "DEV destination/runtime mismatch: " + key)
    require(cfg.get("SNOWFLAKE_PREPARATION_WAREHOUSE") == "", "Unexpected preparation warehouse")
    require(bool(re.fullmatch(r"[A-Z_][A-Z0-9_]*(?:,[A-Z_][A-Z0-9_]*)*", cfg.get("CRM_TARGET_TABLES", ""))),
            "Invalid CRM target roster")
    require(cfg.get("AUTOMAP_SHARED_CAPACITY_LIMIT", "false") == "false",
            "DEV runtime mismatch: AUTOMAP_SHARED_CAPACITY_LIMIT")
    validate_parallel_settings(cfg)
    from render_spcs_spec import load_parallel_profile
    profile = load_parallel_profile(PROFILE, "DEV", cfg)
    for key, value in profile.items():
        if key in EXPECTED:
            require(value == cfg[key], "DEV profile differs from pinned runtime: " + key)


def verify_deployer():
    data = (ROOT / "scripts/deploy_spcs_client_snow_single_service.ps1").read_bytes().replace(b"\r\n", b"\n")
    blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    require(blob == DEPLOYER_BLOB, "Protected deployer changed; re-review offline slices and live behavior")


def validate_branch(ref, event):
    require(ref == "refs/heads/develop" and event in {"push", "workflow_dispatch"},
            "DEV deployment requires develop push or develop manual dispatch")


def expected_images(kind, tag):
    require(bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", tag)), "Unsafe image tag")
    names = {"sttm-builder": "sttm-builder", "frontend": "frontend", "nginx": "nginx"} if kind == "webapp" else {"automap-worker": "sttm-automap-worker"}
    return {name: f"/{DB.lower()}/{SCHEMA.lower()}/ai_workbench_dev_images/{image}:{tag}"
            for name, image in names.items()}


def image_path(image):
    require(isinstance(image, str), "Missing container image")
    if image.startswith(REGISTRY + "/"):
        return image[len(REGISTRY):]
    return image


def validate_deep_defaults(container, *, require_all=False):
    values = container.get("env", {})
    backend = container["name"] in BACKEND_CONTAINERS
    enabled = container["name"] == "sttm-builder" and values.get("MIGRATION_AGENT_ENABLED") == "true"
    expected_runtime = DEEP_WEB_RUNTIME if enabled else DEEP_RUNTIME_DEFAULTS
    for key, value in values.items():
        require(key != "DEEP_AGENT_RUNTIME_ENV", "Unreviewed Deep render block (values withheld)")
        if key.startswith(("MIGRATION_AGENT_", "ASSISTANT_")) and key != "ASSISTANT_STREAMING_V2":
            require(backend and key in expected_runtime and value == expected_runtime[key],
                    "Unreviewed Deep runtime field: " + (key if key in expected_runtime else "<redacted-key>"))
    if backend and require_all:
        require(values.get("AUTOMAP_SHARED_CAPACITY_LIMIT") == "false",
                "Rendered runtime mismatch: AUTOMAP_SHARED_CAPACITY_LIMIT")
    # An enabled web backend must carry the complete reviewed policy, never a mix.
    if container["name"] == "sttm-builder" and (require_all or enabled):
        for key, expected in DEEP_WEB_RUNTIME.items():
            require(values.get(key) == expected, "Rendered Deep policy mismatch: " + key)


def validate_spec(spec, cfg, kind, tag):
    containers = spec["spec"]["containers"]
    images = expected_images(kind, tag)
    require(len(containers) == len(images) and {item["name"] for item in containers} == set(images),
            "Unexpected DEV containers")
    for container in containers:
        validate_deep_defaults(container, require_all=True)
        require(image_path(container["image"]) == images[container["name"]], "Wrong rendered DEV image")
        values = container.get("env", {})
        for key, value in values.items():
            if (key in cfg and key != "AUTO_MAPPING_SERVICE_URL" and
                    not (container["name"] == "automap-worker" and key in DEEP_RUNTIME_DEFAULTS)):
                require(str(value) == cfg[key], "Rendered config mismatch: " + key)
            if key.startswith("SNOWFLAKE_") and key.endswith(("_TABLE", "_STAGE", "_PROCEDURE", "_SEARCH_SERVICE")):
                require(isinstance(value, str) and (re.fullmatch(r"[A-Z_][A-Z0-9_]*", value) or
                        re.fullmatch(re.escape(PREFIX) + r"[A-Z_][A-Z0-9_]*", value)), "Rendered non-DEV object: " + key)
        if container["name"] in {"sttm-builder", "automap-worker"}:
            for key, expected in RUNTIME.items():
                require(values.get(key) == expected, "Rendered runtime mismatch: " + key)
        if container["name"] == "sttm-builder":
            internal = "http://workbench-automap-dev.sch-sttm-metadata.ffp-hdp-dlab-db-dev.snowflakecomputing.internal:8000"
            require(values.get("AUTO_MAPPING_SERVICE_URL") == internal, "Wrong resolved worker URL")
            secrets = container.get("secrets", [])
            require(len(secrets) == 4, "Missing OAuth secret mappings")
            require({entry["snowflakeSecret"] for entry in secrets} == {
                cfg["SNOWFLAKE_OAUTH_CLIENT_SECRET_OBJECT"], cfg["SNOWFLAKE_OAUTH_SESSION_SECRET_OBJECT"]},
                "Non-DEV secret mapping")
    require("${" not in json.dumps(spec), "Unresolved spec placeholder")


def normalized_rows(payload):
    require(isinstance(payload, list) and all(isinstance(row, dict) for row in payload),
            "Unexpected Snow CLI JSON shape")
    require(all(len({key.lower() for key in row}) == len(row) for row in payload),
            "Ambiguous Snow CLI JSON keys")
    return [{key.lower(): value for key, value in row.items()} for row in payload]


def sql_rows(snow, query, timeout=60):
    # Temporary connection prevents saved connection/default context overriding DEV.
    result = subprocess.run([snow, "sql", "-x", "--format", "JSON", "-q", query],
                            capture_output=True, text=True, timeout=timeout, check=False)
    require(result.returncode == 0, "Snowflake read failed; deployment blocked (details withheld)")
    return normalized_rows(json.loads(result.stdout))


def validate_live_service(row, cfg, kind):
    service, replicas = SERVICES[kind]
    for key, expected in {"name": service, "database_name": DB, "schema_name": SCHEMA,
                          "owner": ROLE, "compute_pool": cfg["SNOWFLAKE_COMPUTE_POOL"]}.items():
        require(row.get(key) == expected, "Live DEV service mismatch: " + key)
    require(str(row.get("min_instances")) == str(replicas) and str(row.get("max_instances")) == str(replicas),
            "Live DEV replica bounds differ; resizing is not authorized")
    require(row.get("status") == "RUNNING" and str(row.get("is_upgrading")).lower() == "false",
            "Live DEV service is not stable")
    require(str(row.get("current_instances")) == str(replicas) and str(row.get("target_instances")) == str(replicas),
            "Live DEV replica count differs")
    spec = yaml.safe_load(row.get("spec") or "")
    require(isinstance(spec, dict), "Live owner-visible spec missing; runtime cannot be verified")
    containers = spec.get("spec", {}).get("containers", [])
    require(len(containers) == len(expected_images(kind, "old")) and
            {item.get("name") for item in containers} == set(expected_images(kind, "old")),
            "Live container topology differs; removal/addition is not authorized")
    for container in containers:
        validate_deep_defaults(container)
    name = "sttm-builder" if kind == "webapp" else "automap-worker"
    matches = [item for item in containers if item.get("name") == name]
    require(len(matches) == 1, "Live runtime container missing or ambiguous")
    values = matches[0].get("env", {})
    for key, expected in {**RUNTIME, **ABSENT_MODE_DEFAULTS}.items():
        actual = values[key] if key in values else ABSENT_MODE_DEFAULTS.get(key)
        require(actual == expected, "Live parallel-v1 prerequisite missing/different: " + key)
    # Do not silently discard an unknown active mode when deploying older code.
    for key, value in values.items():
        if key.startswith("AUTOMAP_") and key not in RUNTIME and key not in ABSENT_MODE_DEFAULTS:
            from render_spcs_spec import PARALLEL_DEFAULTS
            require(key in PARALLEL_DEFAULTS and value == PARALLEL_DEFAULTS[key],
                    "Unreviewed live Auto-map setting: " + key)
    for key in ("SNOWFLAKE_WAREHOUSE", "SNOWFLAKE_CONTROL_WAREHOUSE", "SNOWFLAKE_AGENT_WAREHOUSE",
                "SNOWFLAKE_EXECUTION_WAREHOUSE", "AUTO_MAPPING_WAREHOUSE"):
        require(values.get(key) == cfg[key], "Live warehouse differs: " + key)
    # The worker template does not carry preparation routing; absence is not a warehouse.
    require(values.get("SNOWFLAKE_PREPARATION_WAREHOUSE", "") == "", "Live preparation warehouse differs")
    for key in AGENTS:
        require(values.get(key) == cfg[key], "Live agent target missing/different: " + key)
    for key in ("SNOWFLAKE_DATABASE", "SNOWFLAKE_SCHEMA", "SNOWFLAKE_SEMANTIC_VIEWS_DATABASE",
                "SNOWFLAKE_SEMANTIC_VIEWS_SCHEMA", "SNOWFLAKE_REST_HOST", "SNOWFLAKE_AGENT_ARTIFACT_STAGE"):
        require(values.get(key) == cfg[key], "Live nested destination missing/different: " + key)
    return spec


def ready_rows(rows, images, replicas):
    if len(rows) != len(images) * replicas:
        return False
    found = set()
    for row in rows:
        instance = str(row.get("instance_id", ""))
        name = row.get("container_name")
        identity = (instance, name)
        if (instance not in {str(index) for index in range(replicas)} or name not in images or
                identity in found or row.get("status") != "READY" or
                row.get("instance_status") != "READY" or row.get("service_status") != "RUNNING" or
                image_path(row.get("image_name", "")) != images[name]):
            return False
        found.add(identity)
    return len(found) == len(images) * replicas


# Only source-controlled schema names may appear in diagnostics. Unknown map keys
# can themselves contain credentials; a character/length filter is not sufficient.
DIAGNOSTIC_FIELDS = frozenset({
    "spec", "containers", "name", "image", "env", "secrets", "snowflakeSecret",
    "objectName", "secretKeyRef", "envVarName", "directoryPath", "command", "args",
    "resources", "requests", "limits", "cpu", "memory", "gpu", "readinessProbe",
    "port", "path", "httpGet", "initialDelaySeconds", "periodSeconds",
    "endpoints", "public", "protocol", "targetPort", "capabilities",
    "securityContext", "runAsUser", "runAsGroup", "privileged", "allowPrivilegeEscalation",
    "volumes", "volumeMounts", "mountPath", "source", "uid", "gid", "blockConfig",
    "size", "serviceRoles", "endpointsRoles", "roles", "stageConfig", "stage",
    "logExporters", "eventTableConfig", "logLevel", "platformMonitor",
    "enableIngress", "executeAsCaller", "enableCustomCredentials", "mountSessionToken",
})


def changed_spec_paths(before, after):
    """Bounded JSON-style paths only; never stringify values or untrusted keys."""
    paths = []
    visits = 0
    truncated = False
    missing = object()

    def visit(left, right, path, depth):
        nonlocal visits, truncated
        if len(paths) >= 12 or visits >= 2048:
            truncated = True
            return
        visits += 1
        if left is right:
            return
        if not isinstance(left, (dict, list)) and not isinstance(right, (dict, list)) and left == right:
            return
        if depth >= 8:
            paths.append(path + ".<depth-limit>")
        elif isinstance(left, dict) and isinstance(right, dict):
            # Retain input order without sorting/stringifying arbitrary map keys.
            for key in left:
                segment = key if isinstance(key, str) and key in DIAGNOSTIC_FIELDS else "<redacted-key>"
                visit(left[key], right.get(key, missing), path + "." + segment, depth + 1)
                if truncated:
                    break
            if not truncated:
                for key in right:
                    if key not in left:
                        segment = key if isinstance(key, str) and key in DIAGNOSTIC_FIELDS else "<redacted-key>"
                        visit(missing, right[key], path + "." + segment, depth + 1)
                        if truncated:
                            break
        elif isinstance(left, list) and isinstance(right, list):
            for index in range(max(len(left), len(right))):
                visit(left[index] if index < len(left) else missing,
                      right[index] if index < len(right) else missing,
                      path + f"[{index}]", depth + 1)
                if truncated:
                    break
        else:
            paths.append(path)

    visit(before, after, "$", 0)
    # Redacted keys may collapse distinct paths; do not imply an exact diff count.
    summary = ", ".join(dict.fromkeys(paths))
    if truncated:
        summary += ", <additional paths omitted>" if summary else "<paths omitted: traversal limit>"
    return summary


def compare_live_spec(live, rendered):
    """Full structural comparison; allow only reviewed upgrade differences."""
    from copy import deepcopy
    from render_spcs_spec import PARALLEL_DEFAULTS
    before, after = deepcopy(live), deepcopy(rendered)
    for spec in (before, after):
        spec["spec"]["containers"].sort(key=lambda item: item["name"])
        for role in spec.get("serviceRoles", []):
            role["name"] = role["name"].upper()
        for container in spec["spec"]["containers"]:
            # Omission mounts the token, just like explicit true; false remains distinct.
            # https://docs.snowflake.com/en/developer-guide/snowpark-container-services/specification-reference#containers-mountsessiontoken-field
            require(isinstance(container.get("mountSessionToken", True), bool),
                    "Invalid mountSessionToken: expected boolean (values withheld)")
            container.setdefault("mountSessionToken", True)
            container.pop("sha256", None)
            container["image"] = image_path(container["image"]).rsplit(":", 1)[0]
            for secret in container.get("secrets", []):
                if isinstance(secret.get("snowflakeSecret"), dict):
                    secret["snowflakeSecret"] = secret["snowflakeSecret"].get("objectName")
            values = container.get("env", {})
            values.pop("APP_VERSION", None)
            # Deployer pins repository instruction hashes; parallel scan uses its own verified agent.
            for key in ("AGENT_SPEC_SOURCE_MAPPING_SHA256", "AGENT_SPEC_TRANSFORMATION_RULE_SHA256"):
                if key in values:
                    require(bool(re.fullmatch(r"[0-9a-f]{64}", values[key])), "Invalid agent instruction hash")
                    values.pop(key)
    old_containers = {item["name"]: item for item in before["spec"]["containers"]}
    for container in before["spec"]["containers"] + after["spec"]["containers"]:
        validate_deep_defaults(container)
    for container in after["spec"]["containers"]:
        require(container["name"] in old_containers, "Live container topology differs")
        old_env = old_containers[container["name"]].get("env", {})
        new_env = container.get("env", {})
        if container["name"] == "sttm-builder" and new_env.get("MIGRATION_AGENT_ENABLED") == "true":
            # Both sides were validated above: legacy defaults -> enabled, or identical enabled.
            # Normalize only these exact fields on this container; no reverse transition.
            for key in DEEP_WEB_RUNTIME:
                old_env[key] = new_env[key]
        for key in new_env.keys() - old_env.keys():
            # Fast/durable numeric controls are inert with both mode switches false.
            allowed = dict(PARALLEL_DEFAULTS)
            if container["name"] in BACKEND_CONTAINERS:
                allowed.update(DEEP_RUNTIME_DEFAULTS)
            require(key in allowed and new_env[key] == allowed[key],
                    "Unreviewed added runtime field (values withheld): <redacted-key>")
            old_env[key] = new_env[key]
        # Reviewed one-way value changes; any other live/new pair still fails closed.
        for key, old_value, new_value in (("AGENT_OUTBOUND_MESSAGE_MAX_CHARS", "200000", "180000"),
                                          ("AGENT_OUTBOUND_MESSAGE_MAX_BYTES", "262144", "180000"),
                                          ("AGENT_CALLER_INLINE_FALLBACK_LIMIT_BYTES", "1048576", "4194304")):
            if old_env.get(key) == old_value and new_env.get(key) == new_value:
                old_env[key] = new_value
        if old_env != new_env:
            raise ValueError("Unreviewed live environment fields (values withheld); changed paths: " +
                             changed_spec_paths({"env": old_env}, {"env": new_env}))
    if before != after:
        raise ValueError("Unreviewed live service structure drift (values withheld); changed paths: " +
                         changed_spec_paths(before, after))


def validate_cached_baseline(directory, cfg, rendered_specs):
    """Optional local evidence replay; never exports the native specification."""
    failures = []
    for kind, filename in (("webapp", "query_001.json"), ("automap-worker", "query_002.json")):
        payload = json.loads((Path(directory) / filename).read_text(encoding="utf-8-sig"))
        rows = payload["rows"]
        if rows and isinstance(rows[0], list):
            rows = [dict(zip(payload["columns"], row)) for row in rows]
        rows = normalized_rows(rows)
        require(len(rows) == 1, "Cached native service row missing")
        live = validate_live_service(rows[0], cfg, kind)
        try:
            compare_live_spec(live, rendered_specs[kind])
        except ValueError as error:
            failures.append(kind + ": " + str(error))
        else:
            print(kind + ": cached native DEV spec matches reviewed rendering (offline only)")
    require(not failures, "; ".join(failures))
    print("Both cached native DEV specs match reviewed parallel-v1 rendering")


def validate_inventory(cfg, snow):
    import prepare_parallel_automap_infra as parallel_infra
    data = DEV_SCAN_SPEC.read_bytes().replace(b"\r\n", b"\n")
    blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    require(blob == DEV_SCAN_BLOB, "DEV scan baseline changed; review required")
    previous_spec = parallel_infra.SPEC_PATH
    try:
        parallel_infra.SPEC_PATH = DEV_SCAN_SPEC
        for stage, receipt in (("validate-agent", "AUTOMAP_AGENT_SPEC_VERIFIED"),
                               ("validate-pool", "AUTOMAP_POOL_INVENTORY_VERIFIED")):
            rows = sql_rows(snow, parallel_infra.prepare_sql(PROFILE, "DEV", stage))
            require(len(rows) == 1 and list(rows[0].values()) == [receipt],
                    "Parallel-v1 inventory validation failed: " + stage)
    finally:
        parallel_infra.SPEC_PATH = previous_spec
    # Check the archive contract without reading any archived payloads.
    sql_rows(snow, "SELECT OWNER_ID, ACCESS_SCOPE, SNAPSHOT_ID, CONTENT_HASH, BODY, CREATED_AT FROM " +
             cfg["AUTOMAP_PARALLEL_ARCHIVE_TABLE_FQN"] + " LIMIT 0")


def live_preflight(cfg, snow, rendered_specs=None):
    context = sql_rows(snow, "SELECT CURRENT_ORGANIZATION_NAME() AS ORG, CURRENT_ACCOUNT_NAME() AS ACCOUNT, CURRENT_USER() AS USER_NAME, CURRENT_ROLE() AS ROLE_NAME, CURRENT_DATABASE() AS DATABASE_NAME, CURRENT_SCHEMA() AS SCHEMA_NAME, CURRENT_WAREHOUSE() AS WAREHOUSE_NAME")
    expected = {"org": "MHSUEJT", "account": "GD01711", "user_name": cfg["SNOWFLAKE_USER"],
                "role_name": ROLE, "database_name": DB, "schema_name": SCHEMA, "warehouse_name": WAREHOUSE}
    require(context == [expected], "Actual CI identity/context mismatch")
    # Protected helpers use the named connection: verify that identity too.
    named_query = "SELECT CURRENT_ORGANIZATION_NAME() AS ORG, CURRENT_ACCOUNT_NAME() AS ACCOUNT, CURRENT_USER() AS USER_NAME, CURRENT_ROLE() AS ROLE_NAME, CURRENT_DATABASE() AS DATABASE_NAME, CURRENT_WAREHOUSE() AS WAREHOUSE_NAME"
    result = subprocess.run([snow, "sql", "-c", cfg["SNOWFLAKE_CONNECTION"], "--format", "JSON", "-q", named_query],
                            capture_output=True, text=True, timeout=60, check=False)
    require(result.returncode == 0, "Named CI connection read failed")
    require(normalized_rows(json.loads(result.stdout)) == [{key: value for key, value in expected.items() if key != "schema_name"}],
            "Named CI connection differs from guarded DEV identity")
    require(len(sql_rows(snow, f"DESCRIBE COMPUTE POOL {cfg['SNOWFLAKE_COMPUTE_POOL']}")) == 1,
            "Existing DEV compute pool unavailable")
    repositories = sql_rows(snow, f"SHOW IMAGE REPOSITORIES IN SCHEMA {DB}.{SCHEMA}")
    repositories = [row for row in repositories if row.get("name") == cfg["SNOWFLAKE_IMAGE_REPOSITORY"]]
    require(len(repositories) == 1 and repositories[0].get("database_name") == DB and
            repositories[0].get("schema_name") == SCHEMA and
            repositories[0].get("repository_url") == f"{REGISTRY}/{DB.lower()}/{SCHEMA.lower()}/ai_workbench_dev_images",
            "Existing DEV image repository unavailable or mismatched")
    for kind, (service, replicas) in SERVICES.items():
        rows = sql_rows(snow, f"DESCRIBE SERVICE {PREFIX}{service}")
        require(len(rows) == 1, "Live DEV service missing")
        spec = validate_live_service(rows[0], cfg, kind)
        require(rendered_specs is not None, "Both rendered specs are required for live semantic comparison")
        compare_live_spec(spec, rendered_specs[kind])
        images = {item["name"]: image_path(item["image"]) for item in spec["spec"]["containers"]}
        containers = sql_rows(snow, f"SHOW SERVICE CONTAINERS IN SERVICE {PREFIX}{service}")
        require(ready_rows(containers, images, replicas), "Current DEV containers are not all READY")
    for key in ("SNOWFLAKE_SEMANTIC_TABLE_VIEWS_TABLE", "SNOWFLAKE_SEMANTIC_COLUMN_VIEWS_TABLE", "SNOWFLAKE_SEMANTIC_NATIVE_VIEWS_TABLE"):
        sql_rows(snow, f"SELECT 1 FROM {DB}.SCH_STTM_MCP.{cfg[key]} LIMIT 0")
    validate_inventory(cfg, snow)
    print("Live DEV parallel-v1 specs, destinations, replicas, agent, pool and archive verified")


def wait_ready(cfg, snow, tag, timeout=600, interval=10, clock=time.monotonic, sleep=time.sleep, query=sql_rows):
    require(1 <= timeout <= 900 and 0 < interval <= 30, "Invalid bounded readiness interval")
    deadline = clock() + timeout
    while clock() < deadline:
        all_ready = True
        for kind, (service, replicas) in SERVICES.items():
            remaining = deadline - clock()
            if remaining <= 0:
                raise ValueError("Timed out waiting for both DEV services on new images")
            rows = query(snow, f"SHOW SERVICE CONTAINERS IN SERVICE {PREFIX}{service}", timeout=min(60, remaining))
            all_ready = ready_rows(rows, expected_images(kind, tag), replicas) and all_ready
        if all_ready and clock() < deadline:
            print("Both DEV services READY: new images; web=1 and worker=2 replicas")
            return
        sleep(min(interval, max(0, deadline - clock())))
    raise ValueError("Timed out waiting for both DEV services on new images")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--spec-dir")
    parser.add_argument("--baseline-dir", help="Optional local native query_001/002 evidence; offline replay only")
    parser.add_argument("--image-tag", default="offline")
    parser.add_argument("--check-branch", action="store_true")
    parser.add_argument("--live-preflight", action="store_true")
    parser.add_argument("--wait-ready", action="store_true")
    parser.add_argument("--snow", default="snow")
    args = parser.parse_args()
    cfg = load_env(args.env_file)
    validate_config(cfg)
    verify_deployer()
    if args.check_branch:
        validate_branch(os.environ.get("GITHUB_REF"), os.environ.get("GITHUB_EVENT_NAME"))
    rendered_specs = {}
    if args.spec_dir:
        for kind in SERVICES:
            path = Path(args.spec_dir) / f"{kind}.{args.image_tag}.yaml"
            rendered_specs[kind] = yaml.safe_load(path.read_text(encoding="utf-8"))
            validate_spec(rendered_specs[kind], cfg, kind, args.image_tag)
    if args.baseline_dir:
        require(bool(rendered_specs), "Rendered specs required for cached baseline replay")
        validate_cached_baseline(args.baseline_dir, cfg, rendered_specs)
    if args.live_preflight:
        live_preflight(cfg, args.snow, rendered_specs or None)
    if args.wait_ready:
        wait_ready(cfg, args.snow, args.image_tag)
    print("DEV guard passed" + (" (offline only; live prerequisites unverified)" if not (args.live_preflight or args.wait_ready) else ""))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired, yaml.YAMLError) as error:
        # Parsers and subprocesses may carry full specifications or credentials.
        message = str(error) if type(error) is ValueError else type(error).__name__
        sys.exit("DEV gate refused: " + message)
