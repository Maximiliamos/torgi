"""Ensure S5 evidence cannot silently become automatic production import."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/etp-s5-canary-readiness.yml").read_text(
    encoding="utf-8"
)
SCRIPT = (ROOT / "scripts/etp-canary-readiness.ps1").read_text(
    encoding="utf-8"
)
ACCEPTANCE_SCRIPT = (ROOT / "scripts/verify-etp-canary-acceptance.ps1").read_text(
    encoding="utf-8"
)


def test_preflight_only_after_exact_accepted_main():
    # Trigger only after the final functional check and manual acceptance.
    assert '- "P11 production acceptance"' in WORKFLOW
    assert '- "Production functional reliability"' in WORKFLOW
    assert '- "Public WEB smoke"' not in WORKFLOW
    assert '- "Deploy WEB and API to REG.RU"' not in WORKFLOW
    # The verifier still checks all preceding exact-SHA gates.
    assert "Deploy WEB and API to REG.RU" in ACCEPTANCE_SCRIPT
    assert "Production reliability" in ACCEPTANCE_SCRIPT
    assert "github.event.workflow_run.head_sha != ''" in WORKFLOW
    assert "github.event.workflow_run.conclusion == 'success'" in WORKFLOW
    assert "github.event.workflow_run.head_branch == 'main'" in WORKFLOW
    assert "ref: ${{ github.event.workflow_run.head_sha }}" in WORKFLOW
    assert "-ExpectedSha '${{ github.event.workflow_run.head_sha }}'" in WORKFLOW
    assert "bankrotai-home" in WORKFLOW
    assert "if: always()" in WORKFLOW
    assert "etp-s5-canary-readiness" in WORKFLOW


def test_readonly_operator_source_proof_never_invokes_apply_or_db_write():
    assert "verify-etp-canary-acceptance.ps1" in SCRIPT
    assert SCRIPT.index("verify-etp-canary-acceptance.ps1") < SCRIPT.index(
        "$report.restore_verified_backup_available = Test-RecentRestoreVerifiedBackup"
    )
    assert SCRIPT.index("if ($report.restore_verified_backup_available -ne $true)") < SCRIPT.index(
        "docker.exe exec bankrotai-home-ingestion-worker python -m bankrotai.services.etp_manual_import"
    )
    lines = [line for line in SCRIPT.splitlines()
             if "docker.exe exec" in line and not line.lstrip().startswith("#")]
    assert len(lines) == 1
    assert "--limit 2" in lines[0]
    assert "--source $source" in lines[0]
    assert "--apply" not in lines[0]
    assert "production_database_writes = 0" in SCRIPT
    assert "import_executed = $false" in SCRIPT
    assert "ready_for_automatic_sync = $false" in SCRIPT
    assert "map_publication_verified = $false" in SCRIPT
    assert "reconcile_missing = $false" in SCRIPT
    assert "existing_cadastral_collision_checked = $false" in SCRIPT
    assert "existing_cadastral_collision_checked = $true" in SCRIPT
    assert "--audit-collisions" in lines[0]
    assert "$review.new_unconflicted_candidate_count -ne $candidate.verified_detail_count" in SCRIPT
    assert "$review.blocked_candidate_count -ne 0" in SCRIPT
    assert "$review.database_writes -ne 0" in SCRIPT
    assert "$review.revalidate_in_atomic_import -ne $true" in SCRIPT


def test_readiness_requires_real_backup_hash_and_partial_source_details():
    assert "restore_verification -ne 'passed'" in SCRIPT
    assert "source_schema_revision -ne $data.restored_schema_revision" in SCRIPT
    assert "Get-FileHash -Algorithm SHA256" in SCRIPT
    assert "$hours -gt 60" in SCRIPT
    assert "complete_source_inventory -ne $false" in SCRIPT
    assert "persisted_count -ne 0" in SCRIPT
    assert "verified_detail_count -lt 1" in SCRIPT
    assert "verified_detail_count -gt 2" in SCRIPT
    assert "blocked_source_details_unverified" in SCRIPT
    assert "blocking_reasons" in SCRIPT
    assert "manual_source_import_is_separate_action = $true" in SCRIPT

def test_canary_acceptance_refuses_active_or_unreadable_nationwide_ingestion():
    # The bounded production canary must share the same durable active-run
    # protection as Home worker replacement, and must fail closed on DB errors.
    assert "LotSyncRun" in ACCEPTANCE_SCRIPT
    assert 'LotSyncRun.status.in_(("queued", "running"))' in ACCEPTANCE_SCRIPT
    assert "NATIONWIDE_INGESTION_IDLE" in ACCEPTANCE_SCRIPT
    assert "docker.exe exec -i $worker python -" in ACCEPTANCE_SCRIPT
    assert "cannot prove nationwide ingestion is idle" in ACCEPTANCE_SCRIPT
    assert "never clear a lease" in ACCEPTANCE_SCRIPT


def test_s5_retries_after_exact_sha_production_reliability_gate_finishes() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    trigger_block = workflow.split("  workflow_run:", 1)[1].split("  types:", 1)[0]
    assert '"Production reliability"' in trigger_block
    assert '"Production functional reliability"' in trigger_block
    assert '"P11 production acceptance"' in trigger_block
