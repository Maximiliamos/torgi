from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKUP = ROOT / "scripts" / "backup-home-postgres.ps1"
HEALTH = ROOT / "scripts" / "phase3-production-health.ps1"
BACKUP_WORKFLOW = ROOT / ".github" / "workflows" / "phase3-lite-backup.yml"
HEALTH_WORKFLOW = ROOT / ".github" / "workflows" / "phase3-lite-health.yml"


def test_postgres_restore_drill_checks_critical_application_data() -> None:
    script = BACKUP.read_text(encoding="utf-8")
    for table in (
        "processed_lots",
        "lot_geo_snapshots",
        "app_users",
        "lot_sync_runs",
        "map_datasets",
    ):
        assert table in script
    assert "source_schema_revision" in script
    assert "restored_schema_revision" in script
    assert "pg_encoding_to_char(d.encoding)" in script
    assert "source_encoding = $sourceEncoding" in script
    assert "--encoding=$sourceEncoding" in script
    assert "--lc-collate=$sourceCollate" in script
    assert "--lc-ctype=$sourceCtype" in script
    assert "restored_encoding = if ($VerifyRestore)" in script
    assert "restore_verification = $restoreStatus" in script
    assert "sha256 = $checksum" in script
    assert "postgres:17" in script
    assert "--network none" in script


def test_phase3_health_covers_runtime_data_and_disaster_recovery() -> None:
    script = HEALTH.read_text(encoding="utf-8")
    for container in (
        "bankrotai-home-postgres",
        "bankrotai-home-redis",
        "bankrotai-photon",
        "bankrotai-home-secondary",
        "bankrotai-home-ingestion-worker",
        "bankrotai-home-geocoding-worker",
        "bankrotai-home-map-worker",
    ):
        assert container in script
    assert "build_phase3_health" in script
    assert "backup-recent" in script
    assert "restore-verification-recent" in script
    assert "BackupDirectory = 'C:\\BankrotAI\\storage\\dr-backups'" in script
    assert "MaxBackupAgeHours = 60" in script
    assert "MaxVerifiedRestoreAgeHours = 60" in script
    assert "disk-c-headroom" in script
    assert "recommended_gb = 25" in script


def test_phase3_workflows_schedule_health_and_restore_drills_with_deduplicated_alerts() -> None:
    health = HEALTH_WORKFLOW.read_text(encoding="utf-8")
    backup = BACKUP_WORKFLOW.read_text(encoding="utf-8")

    assert "17,47 * * * *" in health
    assert "workflow_run:" in health
    assert "Deploy home secondary origin" in health
    assert "Phase 3 Lite full source reconciliation" in health
    assert "[Phase 3] Production health alert" in health
    assert "[Phase 3] Source health warning" in health
    assert "warning_count" in health
    assert "needs.inspect.outputs.warning_count != '0'" in health
    assert "listForRepo" in health
    assert "state: 'closed'" in health

    assert "17 2 * * *" in backup
    assert "Latest verified C: backup age" in backup
    assert "$ageHours -lt 46" in backup
    assert "-Destination 'C:\\BankrotAI\\storage\\dr-backups'" in backup
    assert "-VerifyRestore" in backup
    assert "-RetainCount 3" in backup
    assert "Remove legacy backup roots after verifying the storage copy" in backup
    assert "docker volume prune" not in backup
    assert "[Phase 3] Backup/restore alert" in backup
    assert "cancel-in-progress: false" in backup
    assert "wait-map-retention:" in backup
    assert "P2 production maintenance" in backup
    assert "Wait for map retention on the same main revision" in backup
    assert "outputs:" in backup
    assert "safe_guard_blocked" in backup
    assert "Refuse production redeploy while nationwide ingestion is active" in backup
    assert "len(failed)==1" in backup
    assert 'IFS=\'|\' read -r run_id run_status run_conclusion' in backup
    assert "needs: [wait-home-deploy, wait-map-retention]" in backup
    assert "needs.wait-map-retention.result == 'success' || needs.wait-home-deploy.outputs.safe_guard_blocked == 'true'" in backup
    assert "if: needs.wait-home-deploy.outputs.safe_guard_blocked != 'true'" in backup

    full_reconcile = (ROOT / ".github" / "workflows" / "phase3-lite-full-reconcile.yml").read_text(encoding="utf-8")
    home_deploy = (ROOT / ".github" / "workflows" / "home-secondary-deploy.yml").read_text(encoding="utf-8")
    assert "_unpaused_source_specs(default_source_specs())" in full_reconcile
    assert "'.github/workflows/home-secondary-deploy.yml'" in full_reconcile
    assert "'src/bankrotai/services/map_builder.py'" in full_reconcile
    assert "'src/bankrotai/torgi_russia.py'" in full_reconcile
    assert "'src/bankrotai/connectors/registry/torgi_russia.py'" in full_reconcile
    assert "configured_sources" in full_reconcile
    assert "source set mismatch" in full_reconcile
    assert "progress_at" in full_reconcile
    assert "lease_expires_at" in full_reconcile
    assert "CELERY_NATIONWIDE_SOFT_TIME_LIMIT=14400" in home_deploy
    assert "CELERY_NATIONWIDE_HARD_TIME_LIMIT=18000" in home_deploy
    assert "Nationwide Celery task limits" in home_deploy
    assert "stalled: no durable source progress" in full_reconcile
    assert "did not reach a terminal state within 85 minutes" not in full_reconcile
    assert "did not reach success within retry deadline" not in full_reconcile
    assert "approved_sources" in full_reconcile
    assert "Refusing partial full reconciliation" in full_reconcile
    for source in (
        "torgi.gov.ru",
        "lot-online.ru",
        "torgi-russia.ru",
        "bidexpert.ru",
        "m-ets.ru",
        "cdtrf.ru",
        "nistp.ru",
    ):
        assert source in full_reconcile

    s3_gc = (ROOT / ".github" / "workflows" / "regru-s3-reference-gc.yml").read_text(encoding="utf-8")
    assert "Invalid S3 object count for" in s3_gc
    assert "python -c 'import json,sys; print(len(json.load(sys.stdin).get(\"Contents\", [])))'" in s3_gc


def test_backup_policy_uses_c_storage_three_verified_generations_and_safe_cleanup() -> None:
    backup_script = BACKUP.read_text(encoding="utf-8")
    workflow = BACKUP_WORKFLOW.read_text(encoding="utf-8")
    assert not (ROOT / "scripts" / "migrate-backups-to-d.ps1").exists()

    assert "Destination = 'C:\\BankrotAI\\storage\\dr-backups'" in backup_script
    assert "RetainCount = 3" in backup_script
    assert "map_storage = $mapStorage" in backup_script
    assert "Retention skipped because the new backup has not passed isolated restore verification." in backup_script
    assert "restoreStatus -ne 'passed'" in backup_script
    assert "Remove legacy backup roots after verifying the storage copy" in workflow
    assert "latest storage backup is not restore-verified" in workflow
    assert "latest storage backup checksum mismatch" in workflow
    assert "docker volume prune" not in workflow
    assert "docker volume prune" not in backup_script


def test_backup_retention_counts_only_restore_verified_pairs() -> None:
    script = BACKUP.read_text(encoding="utf-8")
    retention = script.split("if ($RetainCount -gt 0) {", 1)[1]

    assert "Get-ChildItem -LiteralPath $resolvedDestination -File -Filter 'bankrotai-*.json'" in retention
    assert "$candidate.restore_verification -eq 'passed'" in retention
    assert "$candidate.sha256 -match '^[0-9a-fA-F]{64}$'" in retention
    assert "Test-Path -LiteralPath $candidateDump -PathType Leaf" in retention
    assert "GetFullPath([string]$candidate.backup_file)" in retention
    assert "Sort-Object -Property CreatedAt -Descending" in retention
    assert "Select-Object -Skip $RetainCount" in retention
    assert "Remove-Item -LiteralPath $old.Dump -Force" in retention
    assert "Remove-Item -LiteralPath $old.Metadata -Force" in retention
    assert "Unverified/incomplete backup preserved for operator review" in retention
    assert "Get-ChildItem -LiteralPath $resolvedDestination -File -Filter 'bankrotai-*.dump'" not in retention


def test_postdeploy_source_circuit_recovery_is_all_seven_and_fail_closed() -> None:
    workflow = (
        ROOT / ".github" / "workflows" / "source-circuit-postdeploy-recovery.yml"
    ).read_text(encoding="utf-8")

    assert "Deploy home secondary origin" in workflow
    assert "sources_due_for_probe" in workflow
    assert "record_source_probe" in workflow
    assert "Source circuit recovery did not reach all-seven-ready state" in workflow
    for source in (
        "torgi.gov.ru",
        "lot-online.ru",
        "torgi-russia.ru",
        "bidexpert.ru",
        "m-ets.ru",
        "cdtrf.ru",
        "nistp.ru",
    ):
        assert source in workflow


def test_dump_integrity_checked_across_each_transfer_before_publication() -> None:
    script = BACKUP.read_text(encoding="utf-8")
    ordered = [
        "$sourceHash = Get-ContainerDumpHash $databaseContainer",
        'docker cp "${databaseContainer}:$temporaryDump"',
        "$hostHash -ne $sourceHash",
        'docker cp $backup "${verifyContainer}:/tmp/restore.dump"',
        "$restoreHash = Get-ContainerDumpHash $verifyContainer",
        "$restoreHash -ne $sourceHash",
        "pg_restore --exit-on-error",
        "$checksum -ne $sourceHash",
        "source_dump_sha256 = $sourceHash",
        "restore_dump_sha256 = $restoreHash",
    ]
    positions = [script.index(step) for step in ordered]
    assert positions == sorted(positions)


def test_backup_reuse_requires_matching_file_contents() -> None:
    workflow = BACKUP_WORKFLOW.read_text(encoding="utf-8")
    assert workflow.index("Get-FileHash -LiteralPath $path") < workflow.index("if ($intact)")
    assert workflow.index("if ($intact)") < workflow.index("$due = $false")
    assert ".Hash -eq $expected" in workflow
