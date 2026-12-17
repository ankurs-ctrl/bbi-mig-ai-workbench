"""Offline contracts for component CI; never imports application or deployment code."""

from copy import deepcopy
from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
COMPONENTS = {
    "auth": "services/auth/**",
    "frontend": "frontend/**",
    "nginx": "nginx/**",
    "sttm-builder": "services/sttm-builder/**",
    "sttm-converter": "services/sttm-converter/**",
}
CHECKOUT = "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683"
ARCHIVE_SHA256 = "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8"


class WorkflowLoader(yaml.SafeLoader):
    """Preserve GitHub's 'on' key rather than YAML 1.1's boolean coercion."""


WorkflowLoader.yaml_implicit_resolvers = {
    key: [(tag, regex) for tag, regex in resolvers if tag != "tag:yaml.org,2002:bool"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def parse_workflow(text):
    workflow = yaml.load(text, Loader=WorkflowLoader)
    if not isinstance(workflow, dict) or not workflow.get("on") or not workflow.get("jobs"):
        raise ValueError("Workflow must contain triggers and executable jobs, not a placeholder")
    return workflow


def assert_boundaries(test, workflow, component):
    test.assertEqual(set(workflow), {"name", "on", "permissions", "jobs"})
    test.assertEqual(set(workflow["on"]), {"push", "pull_request"})
    for event in workflow["on"].values():
        test.assertEqual(set(event), {"branches", "paths"})
        test.assertEqual(event["branches"], ["develop"])
        test.assertEqual(event["paths"], [
            COMPONENTS[component],
            f".github/workflows/{component}.yml",
            "scripts/test_component_workflows.py",
        ])
    test.assertEqual(workflow["permissions"], {"contents": "read"})
    test.assertEqual(set(workflow["jobs"]), {"validate-workflow"})
    job = workflow["jobs"]["validate-workflow"]
    test.assertEqual(set(job), {"runs-on", "timeout-minutes", "steps"})
    test.assertEqual(job["runs-on"], "ubuntu-24.04")
    test.assertEqual(job["timeout-minutes"], 10)
    checkout, lint, contract = job["steps"]
    test.assertEqual(set(checkout), {"name", "uses", "with"})
    test.assertEqual(checkout["uses"], CHECKOUT)
    test.assertEqual(checkout["with"], {"persist-credentials": "false"})
    test.assertEqual(set(lint), {"name", "shell", "env", "run"})
    test.assertEqual(lint["shell"], "bash")
    test.assertEqual(lint["env"], {"GH_TOKEN": "${{ github.token }}"})
    test.assertIn("set -euo pipefail", lint["run"])
    test.assertIn("gh release download v1.7.12 --repo rhysd/actionlint", lint["run"])
    test.assertIn(ARCHIVE_SHA256, lint["run"])
    test.assertIn("sha256sum --check --strict", lint["run"])
    test.assertIn(f'"$tool_dir/actionlint" .github/workflows/{component}.yml', lint["run"])
    test.assertNotIn("-ignore", lint["run"])
    test.assertNotIn("|| true", lint["run"])
    test.assertEqual(set(contract), {"name", "run"})
    test.assertEqual(contract["run"].splitlines(), [
        "python3 -m pip install 'PyYAML==6.0.2'",
        "python3 scripts/test_component_workflows.py",
    ])
    scripts = lint["run"] + contract["run"]
    for prohibited in ("secrets.", "snow ", "docker ", "deploy_", "git push", "gh workflow run"):
        test.assertNotIn(prohibited, scripts)


class ComponentWorkflowTests(unittest.TestCase):
    def load_component(self, component):
        return parse_workflow((ROOT / ".github/workflows" / f"{component}.yml").read_text())

    def test_all_five_workflows_have_real_validation_and_safe_scope(self):
        for component in COMPONENTS:
            with self.subTest(component=component):
                assert_boundaries(self, self.load_component(component), component)

    def test_original_comment_only_failure_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_workflow("#sample")

    def test_missing_jobs_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_workflow("on: {push: {branches: [develop]}}")

    def test_no_legacy_deployment_job_can_be_added(self):
        workflow = deepcopy(self.load_component("auth"))
        workflow["jobs"]["deploy"] = {"runs-on": "ubuntu-latest", "steps": []}
        with self.assertRaises(AssertionError):
            assert_boundaries(self, workflow, "auth")

    def test_main_uat_and_wildcard_pushes_are_rejected(self):
        for branch in ("main", "UAT", "*"):
            with self.subTest(branch=branch):
                workflow = deepcopy(self.load_component("auth"))
                workflow["on"]["push"]["branches"] = [branch]
                with self.assertRaises(AssertionError):
                    assert_boundaries(self, workflow, "auth")

    def test_elevated_token_permissions_are_rejected(self):
        workflow = deepcopy(self.load_component("auth"))
        workflow["permissions"]["contents"] = "write"
        with self.assertRaises(AssertionError):
            assert_boundaries(self, workflow, "auth")

    def test_secret_injection_is_rejected(self):
        workflow = deepcopy(self.load_component("auth"))
        workflow["jobs"]["validate-workflow"]["steps"][1]["env"]["KEY"] = "${{ secrets.KEY }}"
        with self.assertRaises(AssertionError):
            assert_boundaries(self, workflow, "auth")

    def test_failure_suppression_is_rejected(self):
        workflow = deepcopy(self.load_component("auth"))
        workflow["jobs"]["validate-workflow"]["continue-on-error"] = True
        with self.assertRaises(AssertionError):
            assert_boundaries(self, workflow, "auth")


if __name__ == "__main__":
    unittest.main(verbosity=2)
