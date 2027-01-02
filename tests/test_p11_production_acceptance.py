from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "p11-production-acceptance.yml"


def test_p11_acceptance_is_main_only_deploy_gated_and_bounded() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "workflow_dispatch:" in text
    assert "schedule:" not in text
    assert "branches: [main]" in text
    assert "cancel-in-progress: true" in text
    push_block = text.split("push:", 1)[1].split("workflow_dispatch:", 1)[0]
    assert "paths:" not in push_block
    assert "Wait for exact Home production revision" in text
    assert "Deploy home secondary origin" in text
    assert "head_sha=$GITHUB_SHA" in text
    assert "&event=push" not in text
    assert '"completed:success" if any' in text
    assert "$minutes = if ($pushRun) { 30 }" in text
    assert text.count("$minutes = if ($pushRun) { 30 }") >= 2
    assert "P11 acceptance may run only from main" in text
    assert "soak_minutes must be between 0 and 60" in text
    assert "timeout-minutes: 150" in text


def test_p11_acceptance_collects_required_production_evidence() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    for marker in (
        "phase3-production-health.ps1",
        "restore_verification",
        "map_delivery_reconciliation_report(session, verify_public_manifest=True)",
        "source_global_network_state",
        "geocoding_progress",
        "home-runner-network-diagnostics.ps1",
        "p11-production-acceptance-",
    ):
        assert marker in text


def test_p11_restart_is_opt_in_and_never_prunes_volumes() -> None:
    text = WORKFLOW.read_text(encoding="utf-8").casefold()

    assert "restart_drill:" in text
    assert "default: false" in text
    assert "github.event_name == 'workflow_dispatch' && inputs.restart_drill" in text
    assert "docker volume prune" not in text
    assert "shutdown" not in text
    assert "restart-computer" not in text


def test_p11_acceptance_requires_current_d_drive_backup_policy() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "C:\\BankrotAI\\storage\\dr-backups" in text
    assert "48-hour policy" in text
    assert "$age -gt 60" in text
    assert "C:\\ProgramData\\BankrotAI\\dr-backups" not in text


def test_p11_acceptance_uses_canonical_photon_container_name() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "'bankrotai-photon'" in text
    assert "'bankrotai-home-photon'" not in text


def test_p11_acceptance_bounds_transient_network_wait() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert 'GeoFailure.status == "network_wait"' in text
    assert "ProcessedLot.duplicate_of_id.is_(None)" in text
    assert "from bankrotai.services.map_lifecycle import active_map_condition" in text
    assert "active_map_condition()" in text
    assert "ProcessedLot.current_geo_lat.is_not(None)" in text
    assert '"P11 active network_wait query diverged from geocoding_progress"' in text
    assert "reported_network_wait = int(geo.get(\"network_wait\") or 0)" in text
    assert "max_allowed = max(25, min(100, math.ceil(max(actionable, 1) * 0.05)))" in text
    assert "stale_cutoff = now - timedelta(minutes=15)" in text
    assert "future_limit = now + timedelta(minutes=30)" in text
    assert '"network_wait exceeds bounded operational queue"' in text
    assert '"stale network_wait rows exceeded retry grace"' in text
    assert '"network_wait retry scheduled outside bounded recovery horizon"' in text
    assert "network_wait == 0" not in text

def test_p11_push_acceptance_is_not_silently_skipped() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    wait_job = text.split("  wait-home-deploy:", 1)[1].split("  accept:", 1)[0]
    assert "if: github.event_name == 'workflow_dispatch'" not in wait_job
    assert "if: github.event_name == 'push'" in wait_job
    accept_job = text.split("  accept:", 1)[1]
    assert "needs: wait-home-deploy" in accept_job
    assert "github.event_name == 'workflow_dispatch' && inputs.restart_drill" in accept_job

def test_p11_map_acceptance_respects_configured_delivery_mode() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "map_delivery_reconciliation_report(session, verify_public_manifest=True)" in text
    assert "settings.map_object_store_enabled" in text
    revision_gate = text.index("assert dataset_matches_current_pipeline(")
    assert revision_gate < text.index('if settings.map_object_store_enabled:', revision_gate)
    assert "Current map pipeline revision does not match installed code" in text
    assert 'manifest.get("not_applicable") is True' in text
    assert 'manifest.get("mode") == "database_api"' in text
    assert "public_object_store" in text
    assert "_verify_public_manifest" not in text
