from scripts.render_spcs_spec import render_template


TEMPLATE = """spec:
  containers:
    - name: backend
    # BEGIN COCO_SIDECAR
    - name: coco-agent
      image: ${IMAGE}
    # END COCO_SIDECAR
    - name: frontend
      image: ${IMAGE}
"""


def test_publication_worker_is_explicit_and_has_no_caller_secrets():
    import yaml
    template = """spec:
  containers:
    - name: sttm-builder
      image: backend:release
      env:
        SNOWFLAKE_DATABASE: UAT
        SNOWFLAKE_SCHEMA: METADATA
        SNOWFLAKE_OAUTH_CLIENT_SECRET: never-copy
"""
    assert len(yaml.safe_load(render_template(template, {}))["spec"]["containers"]) == 1
    spec = yaml.safe_load(render_template(template, {"PUBLICATION_RECOVERY_ENABLED": "true",
                                                   "PUBLICATION_RECOVERY_ROLE": "APPROVED"}))
    worker = spec["spec"]["containers"][1]
    assert worker["name"] == "publication-recovery"
    assert worker["command"] == ["/app/.venv/bin/python"]
    assert worker["args"][:2] == ["-m", "app.core.publication_recovery"]
    assert "--all-projects" in worker["args"]
    assert "SNOWFLAKE_OAUTH_CLIENT_SECRET" not in worker["env"]
    assert worker["image"] == "backend:release"


def test_coco_sidecar_is_removed_by_default():
    rendered = render_template(TEMPLATE, {"IMAGE": "workbench:latest"})

    assert "coco-agent" not in rendered
    assert "frontend" in rendered


def test_coco_sidecar_can_be_restored_explicitly():
    rendered = render_template(
        TEMPLATE,
        {"IMAGE": "workbench:latest", "COCO_SIDECAR_ENABLED": "true"},
    )

    assert "coco-agent" in rendered
    assert "BEGIN COCO_SIDECAR" not in rendered
