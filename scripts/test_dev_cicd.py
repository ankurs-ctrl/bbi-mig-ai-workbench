"""Offline DEV CI regression tests; unittest + existing PyYAML only."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

import dev_cicd_guard as guard

ENV_FILE = guard.ROOT / "infra/snowflake/env/client.dev.env"
WRAPPER = guard.ROOT / "scripts/deploy_dev_cicd.ps1"
WORKFLOW = guard.ROOT / ".github/workflows/pipeline-ai-migration-dev.yml"


def rows_for(kind, tag="new"):
    return [{"instance_id": index, "container_name": name, "status": "READY",
             "instance_status": "READY", "service_status": "RUNNING", "image_name": image}
            for index in range(guard.SERVICES[kind][1])
            for name, image in guard.expected_images(kind, tag).items()]


# Safe projection of native DESCRIBE evidence, 2026-11-12, parallel-dev-20261028-r8.
# Deliberately independent of proposed cfg: no private dump, credentials or archive bodies.
LIVE_ENV = {
    "AUTOMAP_CONTEXT_RETRIEVAL_V1": "true", "AUTOMAP_CONTEXT_BATCH_COUNT": "4",
    "AUTOMAP_PARALLEL_CONTEXT_V1": "true",
    "AUTOMAP_PARALLEL_TEST_AGENT": "FFP_HDP_DLAB_DB_DEV.SCH_STTM_METADATA.AGT_AUTOMAP_SCAN_DEV_TEST",
    "AUTOMAP_PARALLEL_PERMIT_TABLE_FQN": "FFP_HDP_DLAB_DB_DEV.SCH_STTM_METADATA.TBL_AUTOMAP_CALL_ADMISSION_DEV_TEST",
    "AUTOMAP_PARALLEL_ARCHIVE_TABLE_FQN": "FFP_HDP_DLAB_DB_DEV.SCH_STTM_METADATA.TBL_AUTOMAP_CONTEXT_ARCHIVE_DEV_TEST",
    "AUTOMAP_PARALLEL_ACCOUNT_NAMESPACE": "MHSUEJT.GD01711",
    "AUTOMAP_PARALLEL_POOL_EPOCH": "b84e9707-12a3-4aa6-b841-5a1da77e85c8",
    "AUTOMAP_PARALLEL_POOL_CAPACITY": "2", "AUTOMAP_PARALLEL_MAX_WORKERS": "2",
    "AUTOMAP_PARALLEL_MAX_CALLS": "32", "AUTOMAP_PARALLEL_MAX_REDUCTION_ROUNDS": "16",
    "SNOWFLAKE_WRITE_LEASE_POOL_V1": "true", "AUTO_MAPPING_WORKER_MAX_CONCURRENCY": "2",
    "AUTO_MAPPING_PROXY_BATCH_SIZE": "16", "AUTO_MAPPING_PROXY_MAX_IN_FLIGHT": "2",
    "AUTO_MAP_PIPELINE_V2": "true",
    "SNOWFLAKE_DATABASE": "FFP_HDP_DLAB_DB_DEV", "SNOWFLAKE_SCHEMA": "SCH_STTM_METADATA",
    "SNOWFLAKE_SEMANTIC_VIEWS_DATABASE": "FFP_HDP_DLAB_DB_DEV",
    "SNOWFLAKE_SEMANTIC_VIEWS_SCHEMA": "SCH_STTM_MCP",
    "SNOWFLAKE_REST_HOST": "mhsuejt-gd01711.snowflakecomputing.com",
    "SNOWFLAKE_AGENT_ARTIFACT_STAGE": "FFP_HDP_DLAB_DB_DEV.SCH_STTM_METADATA.AI_WORKBENCH_ARTIFACTS",
    "SNOWFLAKE_STTM_BUILDER_AGENT": "FFP_HDP_DLAB_DB_DEV.SCH_STTM_METADATA.AGT_STTM_BUILDER",
    "SNOWFLAKE_SOURCE_MAPPING_AGENT": "FFP_HDP_DLAB_DB_DEV.SCH_STTM_METADATA.AGT_SOURCE_MAPPING",
    "SNOWFLAKE_SEMANTIC_MODEL_AGENT": "FFP_HDP_DLAB_DB_DEV.SCH_STTM_MCP.AGT_SEMANTIC_MODEL_V2",
    "SNOWFLAKE_DBT_CONVERSION_AGENT": "FFP_HDP_DLAB_DB_DEV.SCH_STTM_METADATA.AGT_DBT_CONVERSION",
    "SNOWFLAKE_TEST_CASE_GENERATION_AGENT": "FFP_HDP_DLAB_DB_DEV.SCH_STTM_METADATA.AGT_DBT_TEST_GENERATION",
    "SNOWFLAKE_WORKBENCH_CONVERSATION_AGENT": "FFP_HDP_DLAB_DB_DEV.SCH_STTM_METADATA.AGT_WORKBENCH_CONVERSATION_AGENT",
    "SNOWFLAKE_WAREHOUSE": "FFP_HDP_DLAB_DB_ADHOC_XS_WH_DEV",
    "SNOWFLAKE_CONTROL_WAREHOUSE": "FFP_HDP_DLAB_DB_ADHOC_XS_WH_DEV",
    "SNOWFLAKE_AGENT_WAREHOUSE": "FFP_HDP_DLAB_DB_ADHOC_XS_WH_DEV",
    "SNOWFLAKE_EXECUTION_WAREHOUSE": "FFP_HDP_DLAB_DB_ADHOC_XS_WH_DEV",
    "AUTO_MAPPING_WAREHOUSE": "FFP_HDP_DLAB_DB_ADHOC_XS_WH_DEV",
}


def live_fixture(cfg, kind="webapp"):
    service, replicas = guard.SERVICES[kind]
    runtime_name = "sttm-builder" if kind == "webapp" else "automap-worker"
    env = dict(LIVE_ENV)
    if kind == "webapp":
        env["SNOWFLAKE_PREPARATION_WAREHOUSE"] = ""
    containers = [{"name": name, "image": guard.REGISTRY + image, "env": env if name == runtime_name else {}}
                  for name, image in guard.expected_images(kind, "old").items()]
    return {"name": service, "database_name": guard.DB, "schema_name": guard.SCHEMA,
            "owner": guard.ROLE, "compute_pool": cfg["SNOWFLAKE_COMPUTE_POOL"],
            "min_instances": replicas, "max_instances": replicas, "current_instances": replicas,
            "target_instances": replicas, "status": "RUNNING", "is_upgrading": False,
            "spec": yaml.safe_dump({"spec": {"containers": containers}})}


class DevConfigTests(unittest.TestCase):
    def setUp(self):
        self.cfg = guard.load_env(ENV_FILE)

    def test_approved_config_and_protected_deployer(self):
        guard.validate_config(self.cfg)
        guard.verify_deployer()

    def test_every_pinned_destination_and_runtime_is_required(self):
        for key in guard.EXPECTED:
            with self.subTest(key=key):
                broken = {**self.cfg, key: "WRONG"}
                with self.assertRaises(ValueError):
                    guard.validate_config(broken)
                broken.pop(key)
                with self.assertRaises(ValueError):
                    guard.validate_config(broken)

    def test_nested_destinations_rejected(self):
        for key in ("SNOWFLAKE_AGENT_ARTIFACT_STAGE", "SNOWFLAKE_DERIVED_SOURCES_TABLE",
                    "SNOWFLAKE_PROJECT_ATTRIBUTES_TABLE", "USERS_TABLE",
                    "SNOWFLAKE_CONVERSATION_SEGMENTS_TABLE"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                guard.validate_config({**self.cfg, key: "FOREIGN_DB.SCHEMA.OBJECT"})

    def test_secret_and_overlay_fields_rejected(self):
        for key in ("AUTH_SESSION_SECRET", "AUTH_SESSION_ENCRYPTION_KEY", "SNOWFLAKE_PRIVATE_KEY_FILE",
                    "SNOWFLAKE_OAUTH_SECRET_MAPPINGS", "SNOWFLAKE_PASSWORD", "SNOWFLAKE_TOKEN",
                    "AUTOMAP_DEPLOY_PROFILE_FILE", "UNREVIEWED_FIELD"):
            with self.subTest(key=key), self.assertRaises(ValueError) as caught:
                guard.validate_config({**self.cfg, key: "sensitive-test-marker"})
            self.assertNotIn("sensitive-test-marker", str(caught.exception))

    def test_duplicate_and_malformed_env_are_rejected_without_values(self):
        for text in ("A=one\nA=two\n", "A='sensitive-test-marker'\n", "not an assignment\n", "A=${VALUE}\n"):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "bad.env"
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError) as caught:
                    guard.load_env(path)
                self.assertNotIn("sensitive-test-marker", str(caught.exception))

    def test_branch_and_event_allowlist(self):
        for event in ("push", "workflow_dispatch"):
            guard.validate_branch("refs/heads/develop", event)
        for ref, event in (("refs/heads/UAT", "push"), ("refs/heads/main", "workflow_dispatch"),
                           ("refs/pull/1/merge", "pull_request"), ("refs/heads/develop", "pull_request"),
                           (None, None)):
            with self.subTest(ref=ref, event=event), self.assertRaises(ValueError):
                guard.validate_branch(ref, event)

    def test_parallel_profile_exactly_matches_live_projection(self):
        from prepare_parallel_automap_infra import load_profile
        _, settings = load_profile(guard.PROFILE, "DEV")
        for key in guard.RUNTIME:
            if key in settings:
                self.assertEqual(settings[key], self.cfg[key])
        self.assertEqual(self.cfg["AUTOMAP_PARALLEL_POOL_CAPACITY"], "2")
        self.assertEqual(self.cfg["DEV_RUNTIME_MODE"], "parallel_v1")

    def test_live_requires_explicit_baseline_but_not_new_flags(self):
        for kind in guard.SERVICES:
            fixture = live_fixture(self.cfg, kind)
            guard.validate_live_service(fixture, self.cfg, kind)
            for key in guard.RUNTIME.keys() - guard.ABSENT_MODE_DEFAULTS.keys():
                spec = yaml.safe_load(fixture["spec"])
                spec["spec"]["containers"][0]["env"].pop(key)
                with self.subTest(kind=kind, key=key), self.assertRaises(ValueError):
                    guard.validate_live_service({**fixture, "spec": yaml.safe_dump(spec)}, self.cfg, kind)

    def test_live_spec_inventory_and_replica_drift_fail_closed(self):
        fixture = live_fixture(self.cfg)
        for field, value in (("spec", None), ("max_instances", 3), ("min_instances", 2),
                             ("current_instances", 0), ("compute_pool", "OTHER_POOL"),
                             ("owner", "PUBLIC"), ("status", "SUSPENDED"), ("is_upgrading", True)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                guard.validate_live_service({**fixture, field: value}, self.cfg, "webapp")
        for key, value in (("AUTOMAP_DURABLE_RUNS_V2", "true"), ("AUTOMAP_PARALLEL_POOL_CAPACITY", "12"),
                           ("AUTOMAP_PARALLEL_POOL_EPOCH", "unverified-epoch")):
            spec = yaml.safe_load(fixture["spec"])
            spec["spec"]["containers"][0]["env"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                guard.validate_live_service({**fixture, "spec": yaml.safe_dump(spec)}, self.cfg, "webapp")

    def test_live_unreviewed_extra_container_is_rejected(self):
        fixture = live_fixture(self.cfg)
        spec = yaml.safe_load(fixture["spec"])
        spec["spec"]["containers"].append({"name": "publication-recovery", "image": "old"})
        with self.assertRaisesRegex(ValueError, "topology"):
            guard.validate_live_service({**fixture, "spec": yaml.safe_dump(spec)}, self.cfg, "webapp")

    def test_spec_guard_rejects_nested_mutations(self):
        cfg = self.cfg
        fixture = live_fixture(cfg)
        spec = yaml.safe_load(fixture["spec"])
        backend = spec["spec"]["containers"][0]
        backend["env"] = {**cfg, **guard.DEEP_WEB_RUNTIME, "AUTOMAP_SHARED_CAPACITY_LIMIT": "false"}
        backend["env"]["AUTO_MAPPING_SERVICE_URL"] = "http://workbench-automap-dev.sch-sttm-metadata.ffp-hdp-dlab-db-dev.snowflakecomputing.internal:8000"
        backend["secrets"] = [{"snowflakeSecret": cfg[key]} for key in (
            "SNOWFLAKE_OAUTH_CLIENT_SECRET_OBJECT", "SNOWFLAKE_OAUTH_CLIENT_SECRET_OBJECT",
            "SNOWFLAKE_OAUTH_SESSION_SECRET_OBJECT", "SNOWFLAKE_OAUTH_SESSION_SECRET_OBJECT")]
        guard.validate_spec(spec, cfg, "webapp", "old")
        for key in ("SNOWFLAKE_SOURCE_MAPPING_AGENT", "CRM_TARGET_DATABASE", "AUTO_MAPPING_SERVICE_URL",
                    "SNOWFLAKE_CONVERSATION_TURNS_TABLE", "SNOWFLAKE_OAUTH_AUTHORIZE_URL"):
            changed = deepcopy(spec)
            changed["spec"]["containers"][0]["env"][key] = "FOREIGN_DB.SCHEMA.OBJECT"
            with self.subTest(key=key), self.assertRaises(ValueError):
                guard.validate_spec(changed, cfg, "webapp", "old")
        changed = deepcopy(spec)
        changed["spec"]["containers"][0]["secrets"][0]["snowflakeSecret"] = "FOREIGN_DB.SCHEMA.SECRET"
        with self.assertRaises(ValueError):
            guard.validate_spec(changed, cfg, "webapp", "old")

    def test_json_shape_and_case(self):
        self.assertEqual(guard.normalized_rows([{"STATUS": "READY"}]), [{"status": "READY"}])
        for value in ({"data": []}, None, ["READY"]):
            with self.assertRaises(ValueError):
                guard.normalized_rows(value)

    def test_sql_errors_and_timeout_do_not_pass_or_print_payload(self):
        with patch.object(guard.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "secret", "secret")):
            with self.assertRaisesRegex(ValueError, "read failed") as caught:
                guard.sql_rows("never-executed", "READ-ONLY FIXTURE")
            self.assertNotIn("secret", str(caught.exception))
        with patch.object(guard.subprocess, "run", side_effect=subprocess.TimeoutExpired("test", 1)):
            with self.assertRaises(subprocess.TimeoutExpired):
                guard.sql_rows("never-executed", "READ-ONLY FIXTURE")

    def test_live_preflight_checks_both_services_and_named_identity(self):
        context = {"org": "MHSUEJT", "account": "GD01711", "user_name": self.cfg["SNOWFLAKE_USER"],
                   "role_name": guard.ROLE, "database_name": guard.DB, "schema_name": guard.SCHEMA,
                   "warehouse_name": guard.WAREHOUSE}
        named = [{key: value for key, value in context.items() if key != "schema_name"}]
        seen = []
        def query(snow, sql):
            seen.append(sql)
            if sql.startswith("SELECT CURRENT_"):
                return [context]
            if sql.startswith("SHOW IMAGE REPOSITORIES"):
                return [{"name": "AI_WORKBENCH_DEV_IMAGES", "database_name": guard.DB, "schema_name": guard.SCHEMA,
                         "repository_url": f"{guard.REGISTRY}/{guard.DB.lower()}/{guard.SCHEMA.lower()}/ai_workbench_dev_images"}]
            if sql.startswith("DESCRIBE SERVICE"):
                return [live_fixture(self.cfg, "automap-worker" if "WORKBENCH_AUTOMAP_DEV" in sql else "webapp")]
            if sql.startswith("SHOW SERVICE CONTAINERS"):
                return rows_for("automap-worker" if "WORKBENCH_AUTOMAP_DEV" in sql else "webapp", "old")
            if "AUTOMAP_AGENT_SPEC_VERIFIED" in sql:
                return [{"result": "AUTOMAP_AGENT_SPEC_VERIFIED"}]
            if "AUTOMAP_POOL_INVENTORY_VERIFIED" in sql:
                return [{"result": "AUTOMAP_POOL_INVENTORY_VERIFIED"}]
            return [{}] if sql.startswith("DESCRIBE") else []
        specs = {kind: yaml.safe_load(live_fixture(self.cfg, kind)["spec"]) for kind in guard.SERVICES}
        with patch.object(guard, "sql_rows", side_effect=query), patch.object(guard.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps(named), "")):
            guard.live_preflight(self.cfg, "not-executed", specs)
        self.assertEqual(sum(sql.startswith("DESCRIBE SERVICE") for sql in seen), 2)
        self.assertEqual(sum(sql.startswith("SHOW SERVICE CONTAINERS") for sql in seen), 2)
        self.assertEqual(sum("LIMIT 0" in sql for sql in seen), 4)
        self.assertEqual(sum("EXECUTE IMMEDIATE 'DECLARE" in sql for sql in seen), 2)
        self.assertIn(f"SHOW IMAGE REPOSITORIES IN SCHEMA {guard.DB}.{guard.SCHEMA}", seen)
        self.assertFalse(any(sql.startswith("DESCRIBE IMAGE REPOSITORY") for sql in seen))
        with patch.object(guard, "sql_rows", side_effect=query), patch.object(guard.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "[]", "")):
            with self.assertRaisesRegex(ValueError, "Named CI connection differs"):
                guard.live_preflight(self.cfg, "not-executed")

    def test_absent_code_known_defaults_and_explicit_disabled_modes_pass(self):
        import ast
        from render_spcs_spec import PARALLEL_DEFAULTS
        tree = ast.parse((guard.ROOT / "services/sttm-builder/app/core/config.py").read_text(encoding="utf-8"))
        defaults = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Field":
                keywords = {item.arg: item.value for item in node.keywords}
                if "alias" in keywords and "default" in keywords and isinstance(keywords["alias"], ast.Constant):
                    if keywords["alias"].value in guard.ABSENT_MODE_DEFAULTS:
                        value = ast.literal_eval(keywords["default"])
                        defaults[keywords["alias"].value] = str(value).lower() if isinstance(value, bool) else value
        self.assertEqual(defaults, guard.ABSENT_MODE_DEFAULTS)
        for key, value in defaults.items():
            self.assertEqual(PARALLEL_DEFAULTS[key], value)
        for kind in guard.SERVICES:
            fixture = live_fixture(self.cfg, kind)
            guard.validate_live_service(fixture, self.cfg, kind)
            spec = yaml.safe_load(fixture["spec"])
            spec["spec"]["containers"][0]["env"].update(defaults)
            guard.validate_live_service({**fixture, "spec": yaml.safe_dump(spec)}, self.cfg, kind)

    def test_active_unknown_mode_and_noncanonical_values_fail(self):
        for key, value in (("AUTOMAP_UNKNOWN_MODE_V3", "true"), ("AUTOMAP_FAST_PATH_V1", "true"),
                           ("AUTOMAP_DURABLE_RUNS_V2", "true"), ("AUTOMAP_FAST_PROJECT_IDS", "*"),
                           ("AUTOMAP_FAST_PATH_V1", None), ("AUTOMAP_FAST_PATH_V1", "FALSE")):
            fixture = live_fixture(self.cfg)
            spec = yaml.safe_load(fixture["spec"])
            spec["spec"]["containers"][0]["env"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                guard.validate_live_service({**fixture, "spec": yaml.safe_dump(spec)}, self.cfg, "webapp")

    def test_full_semantic_diff_accepts_only_reviewed_changes(self):
        from render_spcs_spec import PARALLEL_DEFAULTS
        live = yaml.safe_load(live_fixture(self.cfg)["spec"])
        live["spec"]["containers"][0]["env"].update(AGENT_OUTBOUND_MESSAGE_MAX_CHARS="200000", AGENT_OUTBOUND_MESSAGE_MAX_BYTES="262144")
        rendered = deepcopy(live)
        env = rendered["spec"]["containers"][0]["env"]
        env.update({key: value for key, value in PARALLEL_DEFAULTS.items() if key not in env})
        env.update(AGENT_OUTBOUND_MESSAGE_MAX_CHARS="180000", AGENT_OUTBOUND_MESSAGE_MAX_BYTES="180000")
        guard.compare_live_spec(live, rendered)
        for key in ("SNOWFLAKE_SEMANTIC_VIEWS_SCHEMA", "SNOWFLAKE_AGENT_ARTIFACT_STAGE",
                    "SNOWFLAKE_OAUTH_REDIRECT_URI", "AUTO_MAPPING_SERVICE_URL", "TABLE_SELECTION_CACHE_SECONDS"):
            broken = deepcopy(rendered)
            broken["spec"]["containers"][0]["env"][key] = "unreviewed"
            with self.subTest(key=key), self.assertRaises(ValueError):
                guard.compare_live_spec(live, broken)
        for field, value in (("endpoints", []), ("capabilities", {})):
            with self.subTest(field=field), self.assertRaises(ValueError):
                guard.compare_live_spec(live, {**rendered, field: value})

    def test_native_secret_shape_and_container_order_are_semantic(self):
        live = yaml.safe_load(live_fixture(self.cfg)["spec"])
        secret = self.cfg["SNOWFLAKE_OAUTH_CLIENT_SECRET_OBJECT"]
        live["spec"]["containers"][0]["secrets"] = [{"snowflakeSecret": {"objectName": secret},
                                                    "secretKeyRef": "password", "envVarName": "SNOWFLAKE_OAUTH_CLIENT_SECRET"}]
        rendered = deepcopy(live)
        rendered["spec"]["containers"][0]["secrets"][0]["snowflakeSecret"] = secret
        rendered["spec"]["containers"].reverse()
        guard.compare_live_spec(live, rendered)
        changed = deepcopy(rendered)
        changed["spec"]["containers"][-1]["secrets"][0]["envVarName"] = "WRONG_BINDING"
        with self.assertRaises(ValueError):
            guard.compare_live_spec(live, changed)

    def test_structure_diagnostic_preserves_mount_session_token_gate(self):
        for kind in guard.SERVICES:
            live = yaml.safe_load(live_fixture(self.cfg, kind)["spec"])
            names = sorted(item["name"] for item in live["spec"]["containers"])
            for index, container in enumerate(live["spec"]["containers"]):
                disabled = deepcopy(live)
                disabled["spec"]["containers"][index]["mountSessionToken"] = False
                for explicit in (False, True):
                    enabled = deepcopy(live)
                    if explicit:
                        enabled["spec"]["containers"][index]["mountSessionToken"] = True
                    for before, after in ((disabled, enabled), (enabled, disabled)):
                        with self.subTest(kind=kind, index=index, explicit=explicit), self.assertRaises(ValueError) as caught:
                            guard.compare_live_spec(before, after)
                        self.assertEqual(str(caught.exception),
                                         "Unreviewed live service structure drift (values withheld); changed paths: "
                                         f"$.spec.containers[{names.index(container['name'])}].mountSessionToken")

    def test_mount_session_token_omitted_and_true_match_both_directions_without_mutation(self):
        for kind in guard.SERVICES:
            omitted = yaml.safe_load(live_fixture(self.cfg, kind)["spec"])
            for index in range(len(omitted["spec"]["containers"])):
                enabled = deepcopy(omitted)
                enabled["spec"]["containers"][index]["mountSessionToken"] = True
                enabled["spec"]["containers"].reverse()
                snapshots = deepcopy((omitted, enabled))
                with self.subTest(kind=kind, index=index):
                    guard.compare_live_spec(omitted, enabled)
                    guard.compare_live_spec(enabled, omitted)
                    self.assertEqual((omitted, enabled), snapshots)

    def test_mount_session_token_matching_booleans_and_per_container_drift(self):
        for kind in guard.SERVICES:
            for setting in (False, True):
                spec = yaml.safe_load(live_fixture(self.cfg, kind)["spec"])
                for container in spec["spec"]["containers"]:
                    container["mountSessionToken"] = setting
                unchanged = deepcopy(spec)
                with self.subTest(kind=kind, setting=setting):
                    guard.compare_live_spec(spec, deepcopy(spec))
                    self.assertEqual(spec, unchanged)
        live = yaml.safe_load(live_fixture(self.cfg)["spec"])
        live["spec"]["containers"][0]["mountSessionToken"] = False
        changed = deepcopy(live)
        changed["spec"]["containers"][0].pop("mountSessionToken")
        changed["spec"]["containers"][1]["mountSessionToken"] = False
        for before, after in ((live, changed), (changed, live)):
            with self.assertRaisesRegex(ValueError, "mountSessionToken"):
                guard.compare_live_spec(before, after)

    def test_mount_session_token_rejects_explicit_non_booleans_on_either_side(self):
        for kind in guard.SERVICES:
            live = yaml.safe_load(live_fixture(self.cfg, kind)["spec"])
            for index in range(len(live["spec"]["containers"])):
                for value in (None, "true", "false", "", "sensitive-test-marker", 0, 1, 0.0, 1.0, [], {}):
                    invalid = deepcopy(live)
                    invalid["spec"]["containers"][index]["mountSessionToken"] = value
                    enabled = deepcopy(live)
                    enabled["spec"]["containers"][index]["mountSessionToken"] = True
                    disabled = deepcopy(live)
                    disabled["spec"]["containers"][index]["mountSessionToken"] = False
                    for other in (live, enabled, disabled, invalid):
                        for before, after in ((invalid, other), (other, invalid)):
                            with self.subTest(kind=kind, index=index, value=value), self.assertRaises(ValueError) as caught:
                                guard.compare_live_spec(before, after)
                            self.assertEqual(str(caught.exception),
                                             "Invalid mountSessionToken: expected boolean (values withheld)")

    def test_mount_session_token_default_does_not_hide_other_structure_drift(self):
        for kind in guard.SERVICES:
            live = yaml.safe_load(live_fixture(self.cfg, kind)["spec"])
            rendered = deepcopy(live)
            for container in rendered["spec"]["containers"]:
                container["mountSessionToken"] = True
            guard.compare_live_spec(live, rendered)
            changes = []
            for field, value in (("command", ["private-command"]), ("args", ["private-arg"]),
                                 ("resources", {"requests": {"cpu": 1}}),
                                 ("readinessProbe", {"port": 8000, "path": "/private"}),
                                 ("volumeMounts", [{"name": "private", "mountPath": "/private"}]),
                                 ("secrets", [{"snowflakeSecret": "private-secret"}])):
                changed = deepcopy(rendered)
                changed["spec"]["containers"][0][field] = value
                changes.append((field, changed))
            for field, value in (("endpoints", [{"name": "private", "port": 8000}]),
                                 ("volumes", [{"name": "private", "source": "local"}])):
                changed = deepcopy(rendered)
                changed["spec"][field] = value
                changes.append((field, changed))
            changes.append(("capabilities", {**rendered, "capabilities": {"securityContext": {"executeAsCaller": True}}}))
            for field, changed in changes:
                for before, after in ((live, changed), (changed, live)):
                    with self.subTest(kind=kind, field=field), self.assertRaisesRegex(ValueError, "structure drift") as caught:
                        guard.compare_live_spec(before, after)
                    self.assertIn(field, str(caught.exception))
                    self.assertNotIn("private", str(caught.exception))

    def test_cached_comparison_accepts_mount_session_token_default_for_both_services(self):
        from contextlib import redirect_stdout
        from io import StringIO
        for explicit_in_cache in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                specs = {}
                for kind, filename in (("webapp", "query_001.json"), ("automap-worker", "query_002.json")):
                    row = live_fixture(self.cfg, kind)
                    omitted = yaml.safe_load(row["spec"])
                    enabled = deepcopy(omitted)
                    for container in enabled["spec"]["containers"]:
                        container["mountSessionToken"] = True
                    row["spec"] = yaml.safe_dump(enabled if explicit_in_cache else omitted)
                    specs[kind] = omitted if explicit_in_cache else enabled
                    (Path(directory) / filename).write_text(json.dumps({"rows": [row]}), encoding="utf-8")
                output = StringIO()
                with redirect_stdout(output):
                    guard.validate_cached_baseline(directory, self.cfg, specs)
                for kind in guard.SERVICES:
                    self.assertIn(kind + ": cached native DEV spec matches", output.getvalue())
                self.assertIn("Both cached native DEV specs match", output.getvalue())

    def test_structure_diagnostic_reports_added_removed_changed_and_type_paths(self):
        before = {"spec": {"containers": [{"name": "test", "resources": {"cpu": 1},
                                           "args": ["private-old"], "env": {}}]}}
        after = {"spec": {"containers": [{"name": "test", "resources": {"memory": "private-new"},
                                          "args": ["private-new", "private-added"], "env": []}]}}
        summary = guard.changed_spec_paths(before, after)
        self.assertEqual(summary.split(", "), [
            "$.spec.containers[0].resources.cpu", "$.spec.containers[0].resources.memory",
            "$.spec.containers[0].args[0]", "$.spec.containers[0].args[1]", "$.spec.containers[0].env"])
        self.assertNotIn("private", summary)
        self.assertEqual(guard.changed_spec_paths(before, deepcopy(before)), "")

    def test_structure_diagnostic_never_prints_arbitrary_keys_or_values(self):
        for key in ("CREDENTIALLOOKINGBUTALPHANUMERIC", "token/with.~[segments]",
                    "secret\n::error::injected", "x" * 10000, 123, ("secret",)):
            before = {"spec": {"resources": {key: "private-old"}}}
            after = {"spec": {"resources": {key: "private-new"}}}
            self.assertEqual(guard.changed_spec_paths(before, after),
                             "$.spec.resources.<redacted-key>")
        live = yaml.safe_load(live_fixture(self.cfg)["spec"])
        changed = deepcopy(live)
        changed["spec"]["containers"][0]["private-key"] = {"name": "private-value"}
        with self.assertRaises(ValueError) as caught:
            guard.compare_live_spec(live, changed)
        self.assertNotIn("private", str(caught.exception))
        self.assertIn("<redacted-key>", str(caught.exception))

    def test_structure_diagnostic_bounds_count_depth_and_traversal(self):
        summary = guard.changed_spec_paths({"args": list(range(30))}, {"args": [None] * 30})
        self.assertEqual(summary.count("$.args["), 12)
        self.assertIn("additional paths omitted", summary)
        self.assertLess(len(summary), 1800)
        before, after = {}, {"name": "private"}
        for _ in range(100):
            before, after = {"spec": before}, {"spec": after}
        summary = guard.changed_spec_paths(before, after)
        self.assertIn("<depth-limit>", summary)
        self.assertLess(len(summary), 200)
        summary = guard.changed_spec_paths({"args": [0] * 3000}, {"args": [0] * 2999 + [1]})
        self.assertIn("traversal limit", summary)
        self.assertNotIn("2999", summary)

    def test_compare_runtime_diagnostics_redact_untrusted_keys(self):
        for key in ("CREDENTIALLOOKINGBUTALPHANUMERIC", "MIGRATION_AGENT_private-key"):
            live = yaml.safe_load(live_fixture(self.cfg)["spec"])
            changed = deepcopy(live)
            changed["spec"]["containers"][0]["env"][key] = "private-value"
            for before, after in ((live, changed), (changed, live)):
                with self.assertRaises(ValueError) as caught:
                    guard.compare_live_spec(before, after)
                self.assertNotIn(key, str(caught.exception))
                self.assertNotIn("private-value", str(caught.exception))

    def test_cached_comparison_checks_both_services_despite_structure_failure(self):
        from contextlib import redirect_stdout
        from io import StringIO
        with tempfile.TemporaryDirectory() as directory:
            specs = {}
            for kind, filename in (("webapp", "query_001.json"), ("automap-worker", "query_002.json")):
                row = live_fixture(self.cfg, kind)
                specs[kind] = yaml.safe_load(row["spec"])
                (Path(directory) / filename).write_text(json.dumps({"rows": [row]}), encoding="utf-8")
            specs["webapp"]["spec"]["containers"][0]["mountSessionToken"] = False
            output = StringIO()
            with redirect_stdout(output), self.assertRaises(ValueError) as caught:
                guard.validate_cached_baseline(directory, self.cfg, specs)
            self.assertIn("webapp:", str(caught.exception))
            self.assertIn("mountSessionToken", str(caught.exception))
            self.assertIn("automap-worker: cached native DEV spec matches", output.getvalue())
            specs["automap-worker"]["spec"]["containers"][0]["mountSessionToken"] = False
            with self.assertRaises(ValueError) as caught:
                guard.validate_cached_baseline(directory, self.cfg, specs)
            self.assertIn("webapp:", str(caught.exception))
            self.assertIn("automap-worker:", str(caught.exception))

    def test_worker_absent_preparation_warehouse_is_not_invented(self):
        fixture = live_fixture(self.cfg, "automap-worker")
        spec = yaml.safe_load(fixture["spec"])
        self.assertNotIn("SNOWFLAKE_PREPARATION_WAREHOUSE", spec["spec"]["containers"][0]["env"])
        guard.validate_live_service(fixture, self.cfg, "automap-worker")
        spec["spec"]["containers"][0]["env"]["SNOWFLAKE_PREPARATION_WAREHOUSE"] = "UNREVIEWED_WH"
        with self.assertRaises(ValueError):
            guard.validate_live_service({**fixture, "spec": yaml.safe_dump(spec)}, self.cfg, "automap-worker")

    def test_cached_native_row_formats_use_safe_projection(self):
        for array_rows in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                specs = {}
                for kind, filename in (("webapp", "query_001.json"), ("automap-worker", "query_002.json")):
                    row = live_fixture(self.cfg, kind)
                    specs[kind] = yaml.safe_load(row["spec"])
                    payload = {"columns": list(row), "rows": [list(row.values()) if array_rows else row]}
                    (Path(directory) / filename).write_text(json.dumps(payload), encoding="utf-8")
                guard.validate_cached_baseline(directory, self.cfg, specs)

    def test_inventory_uses_only_read_only_existing_stages(self):
        seen = []
        def query(snow, sql):
            seen.append(sql)
            for receipt in ("AUTOMAP_AGENT_SPEC_VERIFIED", "AUTOMAP_POOL_INVENTORY_VERIFIED"):
                if receipt in sql:
                    return [{"result": receipt}]
            return []
        with patch.object(guard, "sql_rows", side_effect=query):
            guard.validate_inventory(self.cfg, "not-executed")
        self.assertEqual(len(seen), 3)
        for sql in seen:
            executable = "\n".join(line for line in sql.splitlines() if not line.startswith("--"))
            self.assertNotRegex(executable, r"(?i)\b(?:INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|TRUNCATE)\s")
        with patch.object(guard, "sql_rows", return_value=[]), self.assertRaises(ValueError):
            guard.validate_inventory(self.cfg, "not-executed")

    def test_only_approved_deep_config_overrides_are_accepted(self):
        self.assertEqual({key: self.cfg[key] for key in guard.DEEP_OVERRIDES}, guard.DEEP_OVERRIDES)
        guard.validate_config(self.cfg)
        for key in (*guard.DEEP_RUNTIME_DEFAULTS, "MIGRATION_AGENT_UNKNOWN", "ASSISTANT_UNKNOWN",
                    "DEEP_AGENT_RUNTIME_ENV", "AUTOMAP_SHARED_CAPACITY_LIMIT"):
            with self.subTest(key=key), self.assertRaises(ValueError) as caught:
                guard.validate_config({**self.cfg, key: "sensitive-test-marker"})
            self.assertNotIn("sensitive-test-marker", str(caught.exception))

    def test_deep_render_requires_enabled_web_and_disabled_automap(self):
        for kind in guard.SERVICES:
            spec = yaml.safe_load(live_fixture(self.cfg, kind)["spec"])
            backend = spec["spec"]["containers"][0]
            backend["env"].update(self.cfg)
            backend["env"].update(guard.DEEP_WEB_RUNTIME if kind == "webapp" else guard.DEEP_RUNTIME_DEFAULTS)
            backend["env"]["AUTOMAP_SHARED_CAPACITY_LIMIT"] = "false"
            if kind == "webapp":
                backend["env"]["AUTO_MAPPING_SERVICE_URL"] = "http://workbench-automap-dev.sch-sttm-metadata.ffp-hdp-dlab-db-dev.snowflakecomputing.internal:8000"
                backend["secrets"] = [{"snowflakeSecret": self.cfg[key]} for key in (
                    "SNOWFLAKE_OAUTH_CLIENT_SECRET_OBJECT", "SNOWFLAKE_OAUTH_CLIENT_SECRET_OBJECT",
                    "SNOWFLAKE_OAUTH_SESSION_SECRET_OBJECT", "SNOWFLAKE_OAUTH_SESSION_SECRET_OBJECT")]
            guard.validate_spec(spec, self.cfg, kind, "old")
            for key in guard.DEEP_RUNTIME_DEFAULTS:
                for value in (None, "changed", True):
                    broken_spec = deepcopy(spec)
                    broken = broken_spec["spec"]["containers"][0]
                    if value is None:
                        broken["env"].pop(key)
                    else:
                        broken["env"][key] = value
                    with self.subTest(kind=kind, key=key, value=value):
                        if value is None and kind == "automap-worker":
                            guard.validate_spec(broken_spec, self.cfg, kind, "old")
                        else:
                            with self.assertRaises(ValueError):
                                guard.validate_spec(broken_spec, self.cfg, kind, "old")
            expected_enabled = "true" if kind == "webapp" else "false"
            self.assertEqual(backend["env"]["MIGRATION_AGENT_ENABLED"], expected_enabled)
            self.assertEqual(backend["env"]["ASSISTANT_INTENT_ROUTING_V1"], expected_enabled)
            legacy = deepcopy(spec)
            legacy["spec"]["containers"][0]["env"].update(guard.DEEP_RUNTIME_DEFAULTS)
            if kind == "webapp":
                with self.assertRaises(ValueError):
                    guard.validate_spec(legacy, self.cfg, kind, "old")
            else:
                guard.validate_spec(legacy, self.cfg, kind, "old")

    def test_deep_compare_only_allows_absent_to_exact_backend_defaults(self):
        for kind in guard.SERVICES:
            live = yaml.safe_load(live_fixture(self.cfg, kind)["spec"])
            rendered = deepcopy(live)
            rendered["spec"]["containers"][0]["env"].update(guard.DEEP_RUNTIME_DEFAULTS)
            unchanged = deepcopy(live)
            guard.compare_live_spec(live, rendered)
            guard.compare_live_spec(rendered, rendered)
            self.assertEqual(live, unchanged)
            for key in guard.DEEP_RUNTIME_DEFAULTS:
                changed = deepcopy(live)
                changed["spec"]["containers"][0]["env"][key] = "changed"
                with self.subTest(kind=kind, key=key), self.assertRaises(ValueError):
                    guard.compare_live_spec(changed, rendered)
                with self.subTest(kind=kind, key=key, direction="added"), self.assertRaises(ValueError):
                    guard.compare_live_spec(live, changed)
            for key in ("MIGRATION_AGENT_UNKNOWN", "ASSISTANT_UNKNOWN"):
                unknown = deepcopy(rendered)
                unknown["spec"]["containers"][0]["env"][key] = "false"
                with self.assertRaises(ValueError):
                    guard.compare_live_spec(unknown, unknown)
            with self.assertRaises(ValueError):
                guard.compare_live_spec(rendered, live)
        live = yaml.safe_load(live_fixture(self.cfg)["spec"])
        for name in ("frontend", "nginx"):
            for key, value in guard.DEEP_RUNTIME_DEFAULTS.items():
                changed = deepcopy(live)
                container = next(item for item in changed["spec"]["containers"] if item["name"] == name)
                container["env"][key] = value
                with self.subTest(container=name, key=key), self.assertRaises(ValueError):
                    guard.compare_live_spec(live, changed)

    def test_deep_capacity_json_exact_types_and_injection_rejection(self):
        scopes_key = "MIGRATION_AGENT_CAPACITY_SCOPES"
        limits_key = "MIGRATION_AGENT_CAPACITY_LIMITS"
        scopes = guard.DEEP_CAPACITY_SCOPES
        limits = {scope: 1 for scope in scopes}
        cases = [
            (scopes_key, json.dumps(scopes[:-1])),
            (scopes_key, json.dumps(scopes + [scopes[0]])),
            (scopes_key, json.dumps([*scopes[:-1], "project:{project}"])),
            (scopes_key, json.dumps(scopes[::-1])),
            (scopes_key, json.dumps({scope: 1 for scope in scopes})),
            (scopes_key, '["sensitive-test-marker"]'),
            (limits_key, json.dumps([1, 1, 1, 1])),
            (limits_key, json.dumps({**limits, scopes[0]: True})),
            (limits_key, json.dumps({**limits, scopes[0]: 1.0})),
            (limits_key, json.dumps({**limits, scopes[0]: "1"})),
            (limits_key, json.dumps({**limits, scopes[0]: 2})),
            (limits_key, json.dumps({**limits, "unexpected": 1})),
            (limits_key, json.dumps({scope: 1 for scope in scopes[1:]})),
            (limits_key, '{"account:{account}":1,' + guard.DEEP_OVERRIDES[limits_key][1:]),
        ]
        for key in (scopes_key, limits_key):
            for value in ("null", "true", "1", '"sensitive-test-marker"', "{", "[] {}",
                          guard.DEEP_OVERRIDES[key] + ';sensitive-test-marker',
                          guard.DEEP_OVERRIDES[key] + ' # sensitive-test-marker',
                          '${sensitive-test-marker}', '`sensitive-test-marker`',
                          "'" + guard.DEEP_OVERRIDES[key] + "'"):
                cases.append((key, value))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capacity.env"
            for key in (scopes_key, limits_key):
                value = guard.DEEP_OVERRIDES[key]
                path.write_text(key + "=" + value + "\n", encoding="utf-8")
                self.assertEqual(guard.load_env(path), {key: value})
            for key, value in cases:
                path.write_text(key + "=" + value + "\n", encoding="utf-8")
                with self.subTest(key=key, value=value), self.assertRaises(ValueError) as caught:
                    guard.load_env(path)
                self.assertNotIn("sensitive-test-marker", str(caught.exception))
                with self.assertRaises(ValueError):
                    guard.validate_config({**self.cfg, key: value})
            for key in ("UNREVIEWED_FIELD", "MIGRATION_AGENT_EFFORT_OVERRIDES"):
                path.write_text(key + '={"test":1}\n', encoding="utf-8")
                with self.assertRaises(ValueError):
                    guard.load_env(path)

    def test_deep_enabled_transition_is_exact_web_only_and_one_way(self):
        absent = yaml.safe_load(live_fixture(self.cfg)["spec"])
        legacy = deepcopy(absent)
        legacy["spec"]["containers"][0]["env"].update(guard.DEEP_RUNTIME_DEFAULTS)
        enabled = deepcopy(absent)
        enabled["spec"]["containers"][0]["env"].update(guard.DEEP_WEB_RUNTIME)
        for before in (absent, legacy, enabled):
            snapshot = deepcopy((before, enabled))
            guard.compare_live_spec(before, enabled)
            self.assertEqual((before, enabled), snapshot)
        for after in (absent, legacy):
            with self.assertRaises(ValueError):
                guard.compare_live_spec(enabled, after)
        for key in guard.DEEP_WEB_RUNTIME:
            for value in (None, "wrong", True):
                broken = deepcopy(enabled)
                env = broken["spec"]["containers"][0]["env"]
                if value is None:
                    env.pop(key)
                else:
                    env[key] = value
                for before, after in ((absent, broken), (broken, enabled), (broken, broken)):
                    with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                        guard.compare_live_spec(before, after)
        for key in ("MIGRATION_AGENT_UNKNOWN", "ASSISTANT_UNKNOWN", "DEEP_AGENT_RUNTIME_ENV"):
            broken = deepcopy(enabled)
            broken["spec"]["containers"][0]["env"][key] = "false"
            with self.assertRaises(ValueError):
                guard.compare_live_spec(broken, broken)
        for kind, names in (("webapp", ("frontend", "nginx")), ("automap-worker", ("automap-worker",))):
            for name in names:
                for key, value in guard.DEEP_OVERRIDES.items():
                    if kind == "automap-worker" and value == guard.DEEP_RUNTIME_DEFAULTS[key]:
                        continue
                    misplaced = yaml.safe_load(live_fixture(self.cfg, kind)["spec"])
                    next(item for item in misplaced["spec"]["containers"] if item["name"] == name)["env"][key] = value
                    with self.subTest(kind=kind, name=name, key=key), self.assertRaises(ValueError):
                        guard.compare_live_spec(misplaced, misplaced)

    def test_live_deep_inventory_accepts_only_legacy_or_complete_enabled_web(self):
        for kind in guard.SERVICES:
            row = live_fixture(self.cfg, kind)
            spec = yaml.safe_load(row["spec"])
            env = spec["spec"]["containers"][0]["env"]
            for policy in ({}, guard.DEEP_RUNTIME_DEFAULTS, guard.DEEP_WEB_RUNTIME):
                env.update(policy)
                candidate = {**row, "spec": yaml.safe_dump(spec)}
                if kind == "automap-worker" and policy == guard.DEEP_WEB_RUNTIME:
                    with self.assertRaises(ValueError):
                        guard.validate_live_service(candidate, self.cfg, kind)
                else:
                    guard.validate_live_service(candidate, self.cfg, kind)
        row = live_fixture(self.cfg)
        spec = yaml.safe_load(row["spec"])
        spec["spec"]["containers"][0]["env"]["MIGRATION_AGENT_ENABLED"] = "true"
        with self.assertRaises(ValueError):
            guard.validate_live_service({**row, "spec": yaml.safe_dump(spec)}, self.cfg, "webapp")

    def test_deep_transition_preserves_all_other_service_fields(self):
        live = yaml.safe_load(live_fixture(self.cfg)["spec"])
        rendered = deepcopy(live)
        rendered["spec"]["containers"][0]["env"].update(guard.DEEP_WEB_RUNTIME)
        changes = []
        for field, value in (("secrets", [{"snowflakeSecret": "private-secret"}]),
                             ("resources", {"requests": {"cpu": 2}}),
                             ("mountSessionToken", False), ("args", ["private-arg"])):
            broken = deepcopy(rendered)
            broken["spec"]["containers"][0][field] = value
            changes.append(broken)
        for field, value in (("endpoints", []), ("volumes", [])):
            broken = deepcopy(rendered)
            broken["spec"][field] = value
            changes.append(broken)
        changes.append({**rendered, "capabilities": {"securityContext": {"executeAsCaller": False}}})
        for key in ("AUTOMAP_DURABLE_RUNS_V2", "AUTOMAP_PARALLEL_POOL_CAPACITY",
                    "SNOWFLAKE_EGRESS_INTEGRATION", "AUTH_MODE", "APP_ROLE_VIEWER"):
            broken = deepcopy(rendered)
            broken["spec"]["containers"][0]["env"][key] = "private-value"
            changes.append(broken)
        for broken in changes:
            with self.assertRaises(ValueError) as caught:
                guard.compare_live_spec(live, broken)
            self.assertNotIn("private", str(caught.exception))

    def test_deployer_hash_normalizes_only_line_endings_and_rejects_drift(self):
        path = guard.ROOT / "scripts/deploy_spcs_client_snow_single_service.ps1"
        data = path.read_bytes().replace(b"\r\n", b"\n")
        for payload in (data, data.replace(b"\n", b"\r\n")):
            with patch.object(Path, "read_bytes", return_value=payload):
                guard.verify_deployer()
        with patch.object(Path, "read_bytes", return_value=data + b"# drift\n"):
            with self.assertRaisesRegex(ValueError, "Protected deployer changed"):
                guard.verify_deployer()

    def test_scan_baseline_exact_git_blob_and_generated_contract(self):
        import hashlib
        import prepare_parallel_automap_infra as parallel_infra
        data = guard.DEV_SCAN_SPEC.read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest(),
                         "afe494d8da11a8af6fd55f127b74ac36732b63ab")
        original = parallel_infra.SPEC_PATH
        seen = []
        def query(snow, sql):
            seen.append(sql)
            receipt = "AUTOMAP_AGENT_SPEC_VERIFIED" if "AUTOMAP_AGENT_SPEC_VERIFIED" in sql else "AUTOMAP_POOL_INVENTORY_VERIFIED"
            return [{"result": receipt}]
        with patch.object(guard, "sql_rows", side_effect=query):
            guard.validate_inventory(self.cfg, "not-executed")
        self.assertIs(parallel_infra.SPEC_PATH, original)
        expected = parallel_infra.literal(json.dumps(yaml.safe_load(data), ensure_ascii=True, separators=(",", ":")))
        self.assertIn("EQUAL_NULL(deployed_spec, PARSE_JSON(" + expected.replace("'", "''") + "))", seen[0])
        self.assertNotIn("Missing or unusable native semantic YAML", seen[0])
        self.assertIn("AUTOMAP_POOL_INVENTORY_VERIFIED", seen[1])
        self.assertIn("LIMIT 0", seen[2])

    def test_scan_baseline_restored_on_query_or_preparation_failure(self):
        import prepare_parallel_automap_infra as parallel_infra
        original = parallel_infra.SPEC_PATH
        with patch.object(guard, "sql_rows", side_effect=ValueError("live mismatch")):
            with self.assertRaisesRegex(ValueError, "live mismatch"):
                guard.validate_inventory(self.cfg, "not-executed")
        self.assertIs(parallel_infra.SPEC_PATH, original)
        with patch.object(parallel_infra, "prepare_sql", side_effect=ValueError("prepare failed")), patch.object(guard, "sql_rows") as query:
            with self.assertRaisesRegex(ValueError, "prepare failed"):
                guard.validate_inventory(self.cfg, "not-executed")
            query.assert_not_called()
        self.assertIs(parallel_infra.SPEC_PATH, original)
        with patch.object(Path, "read_bytes", return_value=b"changed fixture"), patch.object(guard, "sql_rows") as query:
            with self.assertRaisesRegex(ValueError, "scan baseline changed"):
                guard.validate_inventory(self.cfg, "not-executed")
            query.assert_not_called()
        self.assertIs(parallel_infra.SPEC_PATH, original)

    def test_new_reads_use_temporary_connection(self):
        with patch.object(guard.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "[]", "")) as run:
            guard.sql_rows("never-executed", "READ-ONLY FIXTURE", timeout=5)
            self.assertIn("-x", run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs["timeout"], 5)
            self.assertTrue(run.call_args.kwargs["capture_output"])


class ReadinessTests(unittest.TestCase):
    def test_both_services_exact_new_images_and_replicas(self):
        for kind in guard.SERVICES:
            images = guard.expected_images(kind, "new")
            count = guard.SERVICES[kind][1]
            rows = rows_for(kind)
            self.assertTrue(guard.ready_rows(rows, images, count))
            for row in rows:
                row["image_name"] = guard.REGISTRY + row["image_name"]
            self.assertTrue(guard.ready_rows(rows, images, count))

    def test_pending_failed_old_missing_duplicate_extra_and_wrong_account_rejected(self):
        for kind in guard.SERVICES:
            images = guard.expected_images(kind, "new")
            count = guard.SERVICES[kind][1]
            rows = rows_for(kind)
            variants = [[], rows[:-1], rows + [rows[0]], [rows[0]] * len(rows)]
            for field, value in (("status", "PENDING"), ("status", "FAILED"), ("status", "TERMINATING"),
                                 ("image_name", rows[0]["image_name"].replace(":new", ":old")),
                                 ("image_name", "foreign.registry.snowflakecomputing.com" + rows[0]["image_name"]),
                                 ("instance_status", "TERMINATING"), ("service_status", "SUSPENDED"),
                                 ("instance_id", None), ("container_name", "unexpected")):
                broken = deepcopy(rows)
                broken[0][field] = value
                variants.append(broken)
            for variant in variants:
                # A single worker replicated twice is not two distinct instances.
                with self.subTest(kind=kind, variant=variant):
                    self.assertFalse(guard.ready_rows(variant, images, count))

    def test_poll_waits_for_worker_and_eventual_readiness(self):
        now = [0]
        calls = []
        def query(snow, sql, timeout):
            calls.append(sql)
            kind = "automap-worker" if "WORKBENCH_AUTOMAP_DEV" in sql else "webapp"
            result = rows_for(kind)
            if kind == "automap-worker" and now[0] == 0:
                result[1]["status"] = "PENDING"
            return result
        def sleep(seconds):
            now[0] += seconds
        guard.wait_ready({}, "not-executed", "new", timeout=20, interval=2,
                         clock=lambda: now[0], sleep=sleep, query=query)
        self.assertEqual(len(calls), 4)
        self.assertEqual(now[0], 2)

    def test_poll_timeout_is_bounded(self):
        now = [0]
        def sleep(seconds):
            now[0] += seconds
        with self.assertRaisesRegex(ValueError, "Timed out"):
            guard.wait_ready({}, "not-executed", "new", timeout=5, interval=2,
                             clock=lambda: now[0], sleep=sleep, query=lambda *args, **kwargs: [])
        self.assertEqual(now[0], 5)

    def test_poll_permission_failure_is_immediate(self):
        with self.assertRaisesRegex(ValueError, "MONITOR"):
            guard.wait_ready({}, "not-executed", "new", query=lambda *args, **kwargs: guard.require(False, "MONITOR denied"))


class WorkflowTests(unittest.TestCase):
    def test_workflow_trigger_secrets_and_independent_concurrency(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        workflow = yaml.load(text, Loader=yaml.BaseLoader)
        self.assertEqual(workflow["on"]["push"]["branches"], ["develop"])
        self.assertIn("workflow_dispatch", workflow["on"])
        self.assertEqual(workflow["concurrency"], {"group": "dev-snowflake-workbench-deployment", "cancel-in-progress": "false"})
        self.assertEqual(workflow["env"]["AUTOMAP_USE_DURABLE_V2"], "false")
        job = workflow["jobs"]["deploy-workbench"]
        self.assertIn("github.ref == 'refs/heads/develop'", job["if"])
        self.assertEqual(job["environment"], "non-prod-snowflake-workbench")
        self.assertIn("secrets.FFP_HDP_AI_ML_NON_PROD_01_PKCS8", text)
        self.assertIn("secrets.FFP_HDP_AI_ML_NON_PROD_01_PP", text)
        self.assertNotIn("vars.AUTOMAP", text)
        self.assertNotIn("secrets.FFP_HDP_AI_ML_PROD_", text)
        self.assertNotIn("resolve_conflicts", text)
        self.assertIn("github.run_attempt", text)
        self.assertIn("pip install snowflake-snowpark-python PyYAML", text)
        names = [step["name"] for step in job["steps"]]
        self.assertLess(names.index("Offline DEV tests, destinations and both rendered specs"),
                        names.index("Require existing NON_PROD key-pair secrets"))
        self.assertEqual(job["steps"][-1]["if"], "always()")

    def test_render_live_guard_bootstrap_deploy_readiness_order(self):
        text = WRAPPER.read_text()
        positions = [text.index(marker) for marker in (
            "--spec-dir $TemporaryDirectory", "if ($Deploy) {\n        & $PythonExe", "--live-preflight",
            "'bootstrap_sttm_metadata_infra.ps1'", "& $Deployer -EnvFile", "--spec-dir $actualSpecs", "--wait-ready")]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("-EnsureComputePools", text)
        self.assertNotIn("initialize-pool", text)
        self.assertNotIn("prepare_automap_durable", text)
        self.assertNotIn(". $Deployer", text)
        self.assertIn("Get-DevConfigurationSlice", text)

    def test_wrapper_clears_deep_prefixes_and_uses_runtime_env_file(self):
        text = WRAPPER.read_text()
        self.assertIn("^(MIGRATION_AGENT_|ASSISTANT_|", text)
        self.assertIn("--output $output --runtime-env-file $EnvFile", text)
        self.assertIn("$BeforeEnvironment", text)
        self.assertIn("finally {", text)

    def test_cached_evidence_cannot_authorize_deployment(self):
        shell = shutil.which("pwsh") or shutil.which("powershell")
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-File", str(WRAPPER),
                                 "-EnvFile", str(ENV_FILE), "-ImageTag", "offline-test", "-Deploy",
                                 "-BaselineDirectory", str(guard.ROOT)],
                                capture_output=True, text=True, timeout=90)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cached evidence is offline only", result.stdout + result.stderr)
        self.assertNotIn("Configuring", result.stdout)

    def test_real_offline_powershell_renderer_and_ambient_isolation(self):
        shell = shutil.which("pwsh") or shutil.which("powershell")
        self.assertIsNotNone(shell, "PowerShell is required to verify the actual configuration slices")
        env = dict(os.environ)
        env.update({"AUTOMAP_USE_DURABLE_V2": "true", "AUTOMAP_DURABLE_RUNS_V2": "true",
                    "AUTOMAP_DEPLOY_PROFILE_FILE": "must-not-read.json", "PUBLICATION_RECOVERY_ENABLED": "true",
                    "SNOWFLAKE_DATABASE": "DO_NOT_USE", "AUTH_SESSION_SECRET": "sensitive-test-marker",
                    "MIGRATION_AGENT_ENABLED": "false", "ASSISTANT_UNIFIED_HISTORY_V1": "false",
                    "ASSISTANT_INTENT_ROUTING_V1": "false",
                    "MIGRATION_AGENT_MODEL_LIGHT": "wrong-model",
                    "MIGRATION_AGENT_MODEL_MEDIUM": "wrong-model",
                    "MIGRATION_AGENT_MAX_CONCURRENCY": "99",
                    "MIGRATION_AGENT_CAPACITY_SCOPES": "[]",
                    "MIGRATION_AGENT_CAPACITY_LIMITS": "{}",
                    "MIGRATION_AGENT_SOURCE_MAPPING_AGENT": "DO_NOT_USE",
                    "MIGRATION_AGENT_ATTACHMENT_STAGE": "@DO_NOT_USE",
                    "MIGRATION_AGENT_UNKNOWN": "sensitive-test-marker",
                    "ASSISTANT_UNKNOWN": "sensitive-test-marker",
                    "PYTHONDONTWRITEBYTECODE": "1"})
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-File", str(WRAPPER),
                                 "-EnvFile", str(ENV_FILE), "-ImageTag", "offline-test"],
                                env=env, capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Both DEV specs rendered and validated", result.stdout)
        self.assertNotIn("sensitive-test-marker", result.stdout + result.stderr)


LOCAL_ENV_FILE = guard.ROOT / "services/sttm-builder/.env.local"


def local_fallback_limit():
    for line in LOCAL_ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("AGENT_CALLER_INLINE_FALLBACK_LIMIT_BYTES="):
            return line.split("=", 1)[1]
    return None


class LocalInlineFallbackLimitTests(unittest.TestCase):
    def test_reviewed_inline_fallback_increase_is_exact_and_one_way(self):
        key = "AGENT_CALLER_INLINE_FALLBACK_LIMIT_BYTES"
        self.assertEqual(local_fallback_limit(), "4194304")
        cfg = {"SNOWFLAKE_COMPUTE_POOL": guard.EXPECTED["SNOWFLAKE_COMPUTE_POOL"]}

        def specs(kind, runtime, live_value, new_value):
            live = yaml.safe_load(live_fixture(cfg, kind)["spec"])
            next(item for item in live["spec"]["containers"] if item["name"] == runtime)["env"][key] = live_value
            rendered = deepcopy(live)
            next(item for item in rendered["spec"]["containers"] if item["name"] == runtime)["env"][key] = new_value
            return live, rendered

        for kind, runtime in (("webapp", "sttm-builder"), ("automap-worker", "automap-worker")):
            # The reviewed increase, and the already-deployed value on later runs.
            for live_value, new_value in (("1048576", "4194304"), ("4194304", "4194304")):
                with self.subTest(kind=kind, live=live_value, new=new_value):
                    guard.compare_live_spec(*specs(kind, runtime, live_value, new_value))

            for live_value, new_value in (("1048576", "8388608"), ("2097152", "4194304"),
                                          ("4194304", "1048576"), ("1048576", "2097152")):
                with self.subTest(kind=kind, live=live_value, new=new_value), \
                        self.assertRaises(ValueError) as caught:
                    guard.compare_live_spec(*specs(kind, runtime, live_value, new_value))
                self.assertIn("Unreviewed live environment fields", str(caught.exception))
                self.assertNotIn(new_value, str(caught.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
