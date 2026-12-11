from pathlib import Path


WORKFLOW = Path(".github/workflows/home-secondary-deploy.yml")


def test_home_image_build_is_bounded_and_has_offline_source_overlay_fallback() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    overlay = Path("Dockerfile.home-overlay").read_text(encoding="utf-8")

    assert "Test-DockerImage" in workflow
    assert "$ErrorActionPreference = 'SilentlyContinue'" in workflow
    assert "& docker.exe image inspect $Image *> $null" in workflow
    assert "Invoke-BoundedDockerBuild" in workflow
    assert 'Write-Host "Starting $Label with a $TimeoutSeconds second timeout"' in workflow
    assert 'Write-Output "Starting $Label with a $TimeoutSeconds second timeout"' not in workflow
    assert "$process.WaitForExit()" in workflow
    assert "$process.Refresh()" in workflow
    assert "completed with an unavailable process ExitCode; target image exists" in workflow
    assert "if (Test-DockerImage -Image $TargetImage)" in workflow
    assert "fetch-depth: 20" in workflow
    assert "git rev-list --first-parent --max-count=20 $env:GITHUB_SHA" in workflow
    assert "Reused unchanged ancestor runtime image:" in workflow
    assert "git diff --quiet $candidateSha $env:GITHUB_SHA -- src alembic alembic.ini Dockerfile Dockerfile.home-overlay pyproject.toml README.md requirements.lock certs" in workflow
    assert "Timeout = 900; Mode = 'refresh-base'" in workflow
    assert "Timeout = 900; Mode = 'cached-base'" in workflow
    assert "taskkill.exe /PID $process.Id /T /F" in workflow
    assert "Offline source-overlay Docker build: PASS" in workflow
    assert "git diff --quiet $baseSha $env:GITHUB_SHA -- requirements.lock certs" in workflow
    assert "Normalize-OverlayPyproject" in workflow
    assert "$baseNormalized -cne $currentNormalized" in workflow
    assert "production image tag does not expose a deploy SHA" in workflow
    assert "deployed Python $actualPython != required $expectedPython" in workflow
    assert "'--file', 'Dockerfile.home-overlay'" in workflow
    assert "BASE_IMAGE=$overlayBaseTag" in workflow

    assert "ARG BASE_IMAGE" in overlay
    assert "FROM ${BASE_IMAGE}" in overlay
    assert "pip install --no-deps ." in overlay
    assert "pip install -r requirements.lock" not in overlay
    assert "playwright install" not in overlay


def test_home_dockerfile_caches_dependency_layer_before_app_source() -> None:
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")

    requirements_copy = "COPY pyproject.toml README.md requirements.lock ./"
    dependency_install = "pip install -r requirements.lock"
    source_copy = "COPY src ./src"
    package_install = "pip install --no-deps ."

    assert "RUN --mount=type=cache,target=/root/.cache/pip" in dockerfile
    assert dockerfile.index(requirements_copy) < dockerfile.index(dependency_install)
    assert dockerfile.index(dependency_install) < dockerfile.index(source_copy)
    assert dockerfile.index(source_copy) < dockerfile.index(package_install)


def test_home_deploy_keeps_public_api_read_only_and_runs_private_worker() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "'API_READ_ONLY=true'" in workflow
    assert "'API_READ_ONLY=false'" in workflow
    assert "WORKER_CONTAINER: bankrotai-home-ingestion-worker" in workflow
    assert "GEO_WORKER_CONTAINER: bankrotai-home-geocoding-worker" in workflow
    assert "MAP_WORKER_CONTAINER: bankrotai-home-map-worker" in workflow
    assert "REDIS_CONTAINER: bankrotai-home-redis" in workflow
    assert "'celery', '-A', 'bankrotai.tasks:celery_app', 'worker'" in workflow
    assert "Queue = 'ingestion,maintenance'" in workflow
    assert "Queue = 'geocoding'" in workflow
    assert "Queue = 'map'" in workflow
    assert "--concurrency=1" in workflow
    assert "--no-healthcheck" in workflow
    assert "--network $env:DOCKER_NETWORK" in workflow


def test_home_redis_is_authenticated_persistent_and_not_published() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "requirepass $redisPassword" in workflow
    assert "--volume bankrotai-home-redis:/data" in workflow
    assert "redis-password.txt" in workflow
    assert "REDIS_URL=redis://:${redisPassword}@${env:REDIS_CONTAINER}:6379/0" in workflow
    assert 'docker exec --env "REDISCLI_AUTH=$redisPassword"' in workflow
    assert "redis-cli -a" not in workflow
    assert "--publish 127.0.0.1:6379:6379" not in workflow
    assert "--publish 0.0.0.0:6379:6379" not in workflow


def test_home_deploy_preserves_local_database_and_only_checks_schema() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "Restore latest encrypted Neon backup" not in workflow
    assert "BACKUP_ENCRYPTION_PASSWORD" not in workflow
    assert "gh run download" not in workflow
    assert "pg_restore" not in workflow
    assert "python -m bankrotai.cli init-db" not in workflow
    assert "'python','-m','alembic','current','--check-heads'" in workflow



def test_home_deploy_skips_heavy_backup_only_when_schema_is_proven_current() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    precheck = "'python','-m','alembic','current','--check-heads'"
    backup = "'pg_dump'"
    migrate = "'python','-m','alembic','upgrade','head'"

    assert '$schemaAtHead = $false' in workflow
    assert 'if (-not $schemaAtHead)' in workflow
    assert 'Database schema is already at application head; skipping pre-migration backup and migration' in workflow
    assert 'Database schema is not proven current; preserving pre-migration backup and migration path' in workflow
    assert workflow.index(precheck) < workflow.index(backup) < workflow.index(migrate)


def test_home_schema_cleanup_is_idempotent_under_stop_preference() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "function Remove-DockerContainerIfPresent" in workflow
    assert "$ErrorActionPreference = 'SilentlyContinue'" in workflow
    assert "Remove-DockerContainerIfPresent -Name $schemaCheckContainer" in workflow
    assert "Remove-DockerContainerIfPresent -Name $migrationContainer" in workflow
    assert "Remove-DockerContainerIfPresent -Name $verifyContainer" in workflow
    assert "Remove-DockerContainerIfPresent -Name $EphemeralContainerName" in workflow


def test_home_schema_backup_and_migration_commands_are_bounded() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "function Invoke-BoundedDockerCommand" in workflow
    assert "WaitForExit($TimeoutSeconds * 1000)" in workflow
    assert "-TimeoutSeconds 900 -Label \'Pre-migration PostgreSQL backup\'" in workflow
    assert "-TimeoutSeconds 600 -Label \'Alembic schema migration\'" in workflow
    assert "-TimeoutSeconds 120 -Label \'Post-migration Alembic head verification\'" in workflow
    assert "--lock-wait-timeout=30s" in workflow
    assert "Database schema head check timed out; existing production containers were left running" in workflow
    assert "-TimeoutSeconds 900 -Label \'Pre-migration PostgreSQL backup\'" in workflow
    assert "Database migration timed out; backup preserved at $hostBackup and existing production containers were left running" in workflow


def test_home_deploy_clears_only_orphaned_geo_lock_after_worker_stop() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    remove = "docker rm --force $spec.Name"
    clear = "redis-cli DEL bankrotai:geocoding:batch"
    start = '"${env:IMAGE_NAME}:${env:GITHUB_SHA}" @workerArgs'

    assert clear in workflow
    assert workflow.index(remove) < workflow.index(clear) < workflow.index(start)
    assert 'if ($spec.Name -eq $env:GEO_WORKER_CONTAINER)' in workflow


def test_home_deploy_clears_only_orphaned_map_lock_after_worker_stop() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    remove = "docker rm --force $spec.Name"
    clear = "redis-cli DEL bankrotai:map-dataset-build"
    start = '"${env:IMAGE_NAME}:${env:GITHUB_SHA}" @workerArgs'

    assert clear in workflow
    assert workflow.index(remove) < workflow.index(clear) < workflow.index(start)
    assert 'if ($spec.Name -eq $env:MAP_WORKER_CONTAINER)' in workflow


def test_home_deploy_preflights_runner_before_checkout_and_never_prunes_volumes() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    recovery = "Read-only Docker preflight before checkout"
    checkout = "actions/checkout@"
    assert recovery in workflow
    assert workflow.index(recovery) < workflow.index(checkout)
    assert "AUTO_MERGE.lock" in workflow
    assert "packed-refs.lock" in workflow
    assert "runnerTemp" in workflow
    assert "docker system prune" not in workflow
    assert "docker volume prune" not in workflow
    assert "Invoke-DockerCleanup" in workflow
    assert "less than 4 GB free" in workflow
    assert "@('restart',$env:CONTAINER_NAME)" in workflow
    assert "Invoke-DockerEmergency" in workflow
    assert "Docker daemon unavailable" in workflow
    assert "active ingestion/lease cannot be inspected safely" in workflow


def test_home_docker_probe_is_bounded_and_fails_closed_without_wsl_shutdown() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "Invoke-DockerEmergency" in workflow
    assert "WaitForExit($TimeoutSeconds * 1000)" in workflow
    assert "Docker daemon unavailable" in workflow
    assert "active ingestion/lease cannot be inspected safely" in workflow
    assert "Restart-Service -Name 'com.docker.service' -Force" not in workflow
    assert "wsl.exe --shutdown" not in workflow
    assert "Stop-Process" not in workflow
    assert "Docker Desktop/WSL backend recovered successfully" not in workflow


def test_legacy_tbankrot_cookie_migration_cannot_block_home_deploy() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "Legacy TBankrot session could not be migrated; Auth Center will request a fresh login" in workflow
    assert "Copy-Item -LiteralPath $legacyTbankrotCookiePath" in workflow
    assert "-ErrorAction Stop" in workflow
    assert "try {" in workflow
    assert "catch {" in workflow


def test_home_deploy_pre_migration_backup_uses_d_drive() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "$backupRoot = 'D:\\BankrotAI\\db-backups'" in workflow
    assert "Pre-migration backup refused: D: drive is not available" in workflow
    assert "Select-Object -Skip 1" in workflow


def test_schema_native_command_preserves_exit_code_on_windows(tmp_path) -> None:
    import os
    import shutil
    import subprocess
    import textwrap

    import pytest

    if os.name != "nt":
        pytest.skip("Windows PowerShell native-process contract")
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Windows PowerShell unavailable")
    workflow = WORKFLOW.read_text(encoding="utf-8")
    function = workflow.split("          function Invoke-BoundedDockerCommand {", 1)[1].split("          $photon =", 1)[0]
    function = textwrap.dedent("          function Invoke-BoundedDockerCommand {" + function)
    shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe", tmp_path / "docker.exe")
    script = tmp_path / "native-exit.ps1"
    script.write_text(function + """
$ok = Invoke-BoundedDockerCommand -Arguments @('/c','exit','0') -TimeoutSeconds 10 -Label 'success'
$failed = Invoke-BoundedDockerCommand -Arguments @('/c','exit','17') -TimeoutSeconds 10 -Label 'failure'
if ($ok -ne 0 -or $failed -ne 17) { throw "Incorrect native exit codes: $ok,$failed" }
""", encoding="utf-8")
    result = subprocess.run([powershell, "-NoProfile", "-File", str(script)],
                            env={**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"]},
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
