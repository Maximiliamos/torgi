"""Prevent deployment of new code over a running durable nationwide ingestion."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_home_deploy_refuses_active_nationwide_worker_replacement() -> None:
    workflow = (ROOT / ".github/workflows/home-secondary-deploy.yml").read_text(
        encoding="utf-8"
    )
    gate = workflow.index("- name: Refuse production redeploy while nationwide ingestion is active")
    migrate = workflow.index("- name: Backup and migrate database schema before replacing production containers")
    replace = workflow.index("- name: Start private queue and replace API and trusted ingestion worker")
    assert gate < migrate < replace
    block = workflow[gate:migrate]
    assert "home-ingestion-deploy-guard.ps1 -WaitSeconds 1500 -RecordIdentity" in block
    assert workflow.count("-WaitSeconds 1500") == 1
    migration = workflow[migrate:replace]
    assert migration.index("home-ingestion-deploy-guard.ps1 -WaitSeconds 0") < migration.index("$migrationExit = Invoke-BoundedDockerCommand")
    worker = workflow[replace:]
    strict = worker.index("home-ingestion-deploy-guard.ps1 -WaitSeconds 0")
    assert strict < worker.index("docker rm --force $env:CONTAINER_NAME")
    worker_removal = worker.index("docker rm --force $spec.Name")
    assert worker.rindex("home-ingestion-deploy-guard.ps1 -WaitSeconds 0", 0, worker_removal) < worker_removal
    helper = (ROOT / "scripts/home-ingestion-deploy-guard.ps1").read_text(encoding="utf-8")
    probe = (ROOT / "scripts/home_ingestion_deploy_guard.py").read_text(encoding="utf-8")
    assert 'LotSyncRun.status.in_(("queued", "running"))' in probe
    assert "NATIONWIDE_INGESTION_IDLE" in helper and "NATIONWIDE_INGESTION_IDLE" in probe
    assert "'exec','-i',$env:WORKER_CONTAINER,'python','-'" in helper
    assert "Production redeploy blocked until durable nationwide ingestion is terminal" in helper
    assert "worker unavailable" in helper
    assert "$head -ne $env:GITHUB_SHA" in helper
    assert "$after = Get-HomeDeployIdentity" in helper
    assert "$after.Worker -ne $before.Worker -or $after.Image -ne $before.Image" in helper
    assert "session.commit" not in probe and "session.add" not in probe
    assert "docker rm" not in helper and "docker restart" not in helper


def test_home_docker_preflight_never_forces_wsl_or_service_restart() -> None:
    workflow = (ROOT / ".github/workflows/home-secondary-deploy.yml").read_text(
        encoding="utf-8"
    )
    start = workflow.index("- name: Read-only Docker preflight before checkout")
    checkout = workflow.index("- uses: actions/checkout", start)
    block = workflow[start:checkout]
    assert "Docker daemon unavailable" in block
    assert "active ingestion/lease cannot be inspected safely" in block
    assert "Get-Service -Name 'com.docker.service'" in block
    for forbidden in (
        "wsl.exe --shutdown",
        "Stop-Process",
        "Restart-Service",
        "Stop-Service",
        "Start-Service",
        "Docker Desktop.exe",
    ):
        assert forbidden not in block
