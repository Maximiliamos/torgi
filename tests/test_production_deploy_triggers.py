from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REGRU_WORKFLOW = ROOT / ".github" / "workflows" / "regru-deploy.yml"
CLOUDFLARE_WORKFLOW = ROOT / ".github" / "workflows" / "cloudflare-edge-deploy.yml"
HOME_WORKFLOW = ROOT / ".github" / "workflows" / "home-secondary-deploy.yml"


def test_public_production_deploys_cover_every_main_sha() -> None:
    regru = REGRU_WORKFLOW.read_text(encoding="utf-8")
    cloudflare = CLOUDFLARE_WORKFLOW.read_text(encoding="utf-8")

    regru_push = regru.split("push:", 1)[1].split("permissions:", 1)[0]
    cloudflare_push = cloudflare.split("push:", 1)[1].split("pull_request:", 1)[0]
    assert "main" in regru_push
    assert "main" in cloudflare_push
    assert "paths:" not in regru_push
    assert "paths:" not in cloudflare_push

def test_cloudflare_wait_budget_covers_regru_deploy_window() -> None:
    cloudflare = CLOUDFLARE_WORKFLOW.read_text(encoding="utf-8")
    deploy = cloudflare.split("\n  deploy:\n", 1)[1]
    assert "timeout-minutes: 120" in deploy
    assert "for attempt in $(seq 1 720); do" in deploy
    assert 'if test "$attempt" = 720; then' in deploy



def test_staged_s3_readiness_gates_retry_transient_http_failures() -> None:
    for workflow_path in (REGRU_WORKFLOW, CLOUDFLARE_WORKFLOW):
        workflow = workflow_path.read_text(encoding="utf-8")
        assert "for login_attempt in $(seq 1 12); do" in workflow
        assert 'login_ok="yes"' in workflow
        assert "for dataset_attempt in $(seq 1 600); do" in workflow
        assert "api/map/datasets/current" in workflow
        assert "|| true)" in workflow
        assert 'DATASET_READY="no"' in workflow
        assert "2>/dev/null || printf 'no'" in workflow
        assert "staged REG.RU S3 dataset not ready on attempt %s/600; retrying" in workflow
        assert "bundle_manifest_url" in workflow


def test_public_rollout_requires_current_map_pipeline_revision() -> None:
    for workflow_path in (REGRU_WORKFLOW, CLOUDFLARE_WORKFLOW):
        workflow = workflow_path.read_text(encoding="utf-8")
        assert "MAP_DATASET_REVISION" in workflow
        assert "sed -n" in workflow
        assert "map_dataset_version.py" in workflow
        assert 'v.endswith(f"-{r}-bundle-s3")' in workflow
        assert 'v.endswith(f"-{r}-s3")' in workflow


def test_home_rollout_rebuilds_and_verifies_stale_map_revision() -> None:
    workflow = HOME_WORKFLOW.read_text(encoding="utf-8")
    step = workflow.split("- name: Ensure current map pipeline revision is published", 1)[1].split("- name: Verify local API stability", 1)[0]
    assert "MAP_OBJECT_STORE_ENABLED" not in step  # DB mode is also gated.
    assert "current_map_pipeline_state" in step
    assert "Assert-ConfiguredMapDelivery $state" in step
    assert "MAP_S3_ENABLED" in step and "MAP_S3_LAYOUT" in step
    assert "$state.object_store_enabled -ne $expectedStore" in step
    assert "$expectedStore -and $state.layout -ne $expectedLayout" in step
    assert step.count("request_current_pipeline_publication(SessionLocal") == 1
    assert "mark_dirty=_mark_map_dirty" in step
    assert "if (-not $state.matches)" in step
    poll = step.split("foreach ($attempt in 1..180)", 1)[1]
    assert "request_current_pipeline_publication" not in poll
    assert "build_map_dataset_task.run" not in step and "build_map_dataset_task.delay" not in step
    assert "Code installed, map publication pending" in step
    assert "if ($state.object_store_enabled)" in step
    assert "map_dataset_version import MAP_DATASET_REVISION" in step
    assert "pipeline_revision" in step and "wrong pipeline revision" in step


def test_revision_rebuild_wait_windows_cover_home_publication() -> None:
    regru = REGRU_WORKFLOW.read_text(encoding="utf-8")
    cloudflare = CLOUDFLARE_WORKFLOW.read_text(encoding="utf-8")

    assert "timeout-minutes: 120" in regru
    assert "for dataset_attempt in $(seq 1 600); do" in regru
    assert '"$dataset_attempt" = 600' in regru

    assert "timeout-minutes: 120" in cloudflare
    assert "for attempt in $(seq 1 720); do" in cloudflare
    assert "for dataset_attempt in $(seq 1 600); do" in cloudflare
    assert '"$dataset_attempt" = 600' in cloudflare


def test_public_rollout_waits_for_exact_home_revision() -> None:
    regru = REGRU_WORKFLOW.read_text(encoding="utf-8")
    assert "actions: read" in regru
    assert "Wait for exact home deployment before staging REG.RU" in regru
    assert "Deploy home secondary origin" in regru
    assert "head_sha=$GITHUB_SHA&event=push" in regru
    assert 'if [ "$state" = "completed:success" ]' in regru
    assert "Exact home deployment failed" in regru


def test_production_functional_rejects_failed_regru_deployment() -> None:
    workflow = (ROOT / ".github" / "workflows" / "production-functional.yml").read_text(encoding="utf-8")
    assert 'if [ "$RUN_STATE" = "completed:success" ]' in workflow
    assert "REG.RU deployment for $EXPECTED_SHA failed" in workflow
    assert "REG.RU deployment for $EXPECTED_SHA was not found" in workflow
