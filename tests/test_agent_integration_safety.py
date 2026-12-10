from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_p2_docker_failure_is_reported_before_any_cleanup():
    script = (ROOT / "scripts/p2-production-maintenance.ps1").read_text(encoding="utf-8")
    gate = script.split("if ($dockerExit -ne 0) {", 1)[1].split("$runtimeContainers", 1)[0]
    assert "docker_engine_unavailable" in gate
    assert "applied = $false" in gate
    assert "Write-MaintenanceReport -Report $blocked" in gate
    assert "exit 1" in gate


def test_production_integrity_quality_workflow_is_read_only_and_exact_sha():
    workflow = (ROOT / ".github/workflows/data-integrity-quality-readonly.yml").read_text(encoding="utf-8")
    script = (ROOT / "scripts/data_integrity_audit_readonly.py").read_text(encoding="utf-8")
    assert "github.event.workflow_run.conclusion == 'success'" in workflow
    assert "github.event.workflow_run.head_branch == 'main'" in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "bankrotai-home-api:$expected" in workflow
    assert "$after -ne $before" in workflow
    assert "$result.database_writes -ne 0" in workflow
    assert "--include-quality" in workflow
    assert "SET TRANSACTION READ ONLY" in script
    assert "PRAGMA query_only = ON" in script
    assert "current_data_quality_kpi(session)" in script
    assert "session.commit(" not in script
