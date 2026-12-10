[CmdletBinding()]
param(
    [switch]$Apply,
    [switch]$ApplyMapRetention,
    [string]$OutputPath = '',
    [string]$LogDirectory = 'C:\BankrotAI\logs\p2-maintenance',
    [int]$CriticalFreeGb = 15,
    [int]$WarningFreeGb = 25,
    [int]$RetainLogDays = 14,
    [int]$DockerPruneAfterHours = 168
)

$ErrorActionPreference = 'Stop'
$checks = @()
$criticalFailures = 0
$warnings = 0

function Add-Check {
    param(
        [string]$Name,
        [bool]$Ok,
        [string]$Severity = 'critical',
        [hashtable]$Details = @{}
    )
    $entry = [ordered]@{ name = $Name; ok = $Ok; severity = $Severity }
    foreach ($key in $Details.Keys) { $entry[$key] = $Details[$key] }
    $script:checks += $entry
    if (-not $Ok) {
        if ($Severity -eq 'warning') { $script:warnings++ } else { $script:criticalFailures++ }
    }
}

function Get-FreeGb {
    $drive = Get-PSDrive -Name C
    return [math]::Round($drive.Free / 1GB, 2)
}


function Invoke-DockerCleanup {
    param(
        [string[]]$Arguments,
        [int]$TimeoutSeconds = 300
    )
    $argLine = ($Arguments | ForEach-Object {
        if ($_ -match '\s') { '"' + ($_ -replace '"','\"') + '"' } else { $_ }
    }) -join ' '
    $process = Start-Process -FilePath 'docker.exe' -ArgumentList $argLine -PassThru -WindowStyle Hidden
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        try { & taskkill.exe /PID $process.Id /T /F *> $null } catch {}
        Add-Check -Name ('docker-cleanup-timeout:' + ($Arguments -join '-')) -Ok $false -Severity 'warning' -Details @{
            timeout_seconds = $TimeoutSeconds
        }
        return $false
    }
    if ($process.ExitCode -ne 0) {
        Add-Check -Name ('docker-cleanup-exit:' + ($Arguments -join '-')) -Ok $false -Severity 'warning' -Details @{
            exit_code = $process.ExitCode
        }
        return $false
    }
    return $true
}

function Write-MaintenanceReport {
    param([System.Collections.IDictionary]$Report)
    if ($OutputPath) {
        $directory = Split-Path -Parent $OutputPath
        if ($directory) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }
        $Report | ConvertTo-Json -Depth 14 | Set-Content -LiteralPath $OutputPath -Encoding utf8
    }
    New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null
    $logPath = Join-Path $LogDirectory ("maintenance-{0}.json" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
    $Report | ConvertTo-Json -Depth 14 | Set-Content -LiteralPath $logPath -Encoding utf8
    $Report | ConvertTo-Json -Depth 14
}

$beforeFree = Get-FreeGb
$dockerBefore = ''
$dockerExit = 1
$previousErrorActionPreference = $ErrorActionPreference
try {
    # Windows PowerShell can turn native stderr into a terminating error under Stop.
    $ErrorActionPreference = 'Continue'
    $dockerCommand = Get-Command docker.exe -ErrorAction Stop
    $dockerBefore = (& $dockerCommand.Source system df 2>&1 | Out-String).Trim()
    $dockerExit = $LASTEXITCODE
} catch {
    $dockerBefore = $_.Exception.Message
} finally {
    $ErrorActionPreference = $previousErrorActionPreference
}
if ($dockerExit -ne 0) {
    Add-Check -Name 'docker-system-df' -Ok $false -Details @{ phase = 'before'; exit_code = $dockerExit }
    $blocked = [ordered]@{
        checked_at = (Get-Date).ToUniversalTime().ToString('o')
        applied = $false
        map_retention_applied = $false
        healthy = $false
        blocked_reason = 'docker_engine_unavailable'
        requested_apply = [bool]$Apply
        critical_failure_count = $criticalFailures
        warning_count = $warnings
        disk_free_gb_before = $beforeFree
        disk_free_gb_after = $beforeFree
        deleted_old_log_files = 0
        map_retention = $null
        docker_system_df_before = $dockerBefore
        docker_system_df_after = $null
        checks = $checks
    }
    Write-MaintenanceReport -Report $blocked
    exit 1
}

$runtimeContainers = @(
    'bankrotai-home-secondary',
    'bankrotai-home-ingestion-worker',
    'bankrotai-home-geocoding-worker',
    'bankrotai-home-map-worker'
)
foreach ($container in $runtimeContainers) {
    $configJson = docker inspect --format '{{json .HostConfig.LogConfig}}' $container 2>$null
    $ok = $false
    $maxSize = $null
    $maxFile = $null
    if ($LASTEXITCODE -eq 0 -and $configJson) {
        try {
            $config = $configJson | ConvertFrom-Json
            $maxSize = $config.Config.'max-size'
            $maxFile = $config.Config.'max-file'
            $ok = $maxSize -eq '20m' -and $maxFile -eq '5'
        } catch {}
    }
    Add-Check -Name "docker-log-rotation:$container" -Ok $ok -Details @{
        max_size = $maxSize
        max_file = $maxFile
    }
}

if ($Apply) {
    $criticalBeforeDockerCleanup = (Get-FreeGb) -lt $CriticalFreeGb
    if ($criticalBeforeDockerCleanup) {
        [void](Invoke-DockerCleanup -Arguments @('container','prune','--force') -TimeoutSeconds 120)
        [void](Invoke-DockerCleanup -Arguments @('image','prune','--all','--force','--filter','until=24h') -TimeoutSeconds 300)
        [void](Invoke-DockerCleanup -Arguments @('builder','prune','--all','--force','--filter','until=24h') -TimeoutSeconds 300)
    } else {
        [void](Invoke-DockerCleanup -Arguments @('image','prune','--force','--filter',"until=$($DockerPruneAfterHours)h") -TimeoutSeconds 180)
        [void](Invoke-DockerCleanup -Arguments @('builder','prune','--force','--filter',"until=$($DockerPruneAfterHours)h") -TimeoutSeconds 180)
    }
}

$mapApply = [bool]($Apply -or $ApplyMapRetention)
$mapCommand = if ($mapApply) {
    "import json; from bankrotai.tasks import cleanup_old_map_datasets_task; print(json.dumps(cleanup_old_map_datasets_task.run(), default=str))"
} else {
    "import json; from bankrotai.db import SessionLocal; from bankrotai.services.map_builder import cleanup_map_datasets; print(json.dumps(cleanup_map_datasets(SessionLocal, retain_previous_ready=2, min_age_hours=1, building_min_age_hours=6, apply=False), default=str))"
}
$mapJson = docker exec bankrotai-home-map-worker python -c $mapCommand
if ($LASTEXITCODE -ne 0 -or -not $mapJson) {
    Add-Check -Name 'map-retention' -Ok $false -Details @{ apply = $mapApply }
    $mapRetention = $null
} else {
    $mapRetention = ($mapJson | Select-Object -Last 1) | ConvertFrom-Json
    $candidateCount = if ($null -ne $mapRetention.candidate_dataset_count) { [int]$mapRetention.candidate_dataset_count } else { 0 }
    Add-Check -Name 'map-retention' -Ok $true -Details @{
        apply = $mapApply
        candidate_dataset_count = $candidateCount
    }
    if ($mapApply) {
        $remainingCandidateCount = if ($null -ne $mapRetention.remaining_candidate_dataset_count) {
            [int]$mapRetention.remaining_candidate_dataset_count
        } else {
            0
        }
        $tileBudgetExhausted = [bool]$mapRetention.tile_budget_exhausted
        Add-Check -Name 'map-retention-backlog' `
            -Ok ($remainingCandidateCount -eq 0 -and -not $tileBudgetExhausted) `
            -Severity 'warning' `
            -Details @{
                remaining_candidate_dataset_count = $remainingCandidateCount
                deleted_dataset_count = [int]($mapRetention.deleted_dataset_count)
                deleted_tile_count = [long]($mapRetention.deleted_tile_count)
                tile_budget_exhausted = $tileBudgetExhausted
            }
    }
}

New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null
$cutoff = (Get-Date).ToUniversalTime().AddDays(-[math]::Max(1, $RetainLogDays))
$logRoots = @(
    'C:\BankrotAI\logs\phase3-health',
    $LogDirectory
)
$deletedLogs = 0
if ($Apply) {
    foreach ($root in $logRoots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        $expired = @(Get-ChildItem -LiteralPath $root -File -ErrorAction SilentlyContinue |
            Where-Object LastWriteTimeUtc -lt $cutoff)
        foreach ($file in $expired) {
            Remove-Item -LiteralPath $file.FullName -Force
            $deletedLogs++
        }
    }
}

if ($Apply -and (Get-FreeGb) -lt $CriticalFreeGb) {
    $drBackupRoot = 'C:\ProgramData\BankrotAI\dr-backups'
    if (Test-Path -LiteralPath $drBackupRoot) {
        $dumpFiles = @(Get-ChildItem -LiteralPath $drBackupRoot -File -Filter 'bankrotai-*.dump' |
            Sort-Object LastWriteTimeUtc -Descending)
        $protected = New-Object 'System.Collections.Generic.HashSet[string]'
        $verified = @(Get-ChildItem -LiteralPath $drBackupRoot -File -Filter 'bankrotai-*.json' |
            Sort-Object LastWriteTimeUtc -Descending |
            ForEach-Object {
                try {
                    $meta = Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json
                    if ($meta.restore_verification -eq 'passed' -and $meta.backup_file) { $meta }
                } catch {}
            } | Select-Object -First 1)
        if ($verified.Count -gt 0 -and
            (Test-Path -LiteralPath ([string]$verified[0].backup_file))) {
            [void]$protected.Add([string]$verified[0].backup_file)
        } elseif ($dumpFiles.Count -gt 0) {
            [void]$protected.Add($dumpFiles[0].FullName)
        }
        foreach ($dump in ($dumpFiles | Sort-Object LastWriteTimeUtc)) {
            if ($protected.Contains($dump.FullName)) { continue }
            $stem = [System.IO.Path]::GetFileNameWithoutExtension($dump.Name)
            Remove-Item -LiteralPath $dump.FullName -Force
            $metadataPath = Join-Path $drBackupRoot "$stem.json"
            if (Test-Path -LiteralPath $metadataPath) { Remove-Item -LiteralPath $metadataPath -Force }
            if ((Get-FreeGb) -ge $WarningFreeGb) { break }
        }
    }

    if ((Get-FreeGb) -lt $CriticalFreeGb) {
        $migrationRoot = 'C:\ProgramData\BankrotAI\db-backups'
        if (Test-Path -LiteralPath $migrationRoot) {
            Get-ChildItem -LiteralPath $migrationRoot -File -Filter 'pre-migration-*.dump' |
                Sort-Object LastWriteTimeUtc -Descending |
                Select-Object -Skip 1 |
                Remove-Item -Force
        }
    }
}

$afterFree = Get-FreeGb
$dockerAfter = (docker system df 2>&1 | Out-String).Trim()
Add-Check -Name 'disk-c-critical' -Ok ($afterFree -ge $CriticalFreeGb) -Details @{
    free_gb = $afterFree
    minimum_gb = $CriticalFreeGb
}
Add-Check -Name 'disk-c-headroom' -Ok ($afterFree -ge $WarningFreeGb) -Severity 'warning' -Details @{
    free_gb = $afterFree
    recommended_gb = $WarningFreeGb
}

$result = [ordered]@{
    checked_at = (Get-Date).ToUniversalTime().ToString('o')
    applied = [bool]$Apply
    map_retention_applied = $mapApply
    healthy = ($criticalFailures -eq 0)
    critical_failure_count = $criticalFailures
    warning_count = $warnings
    disk_free_gb_before = $beforeFree
    disk_free_gb_after = $afterFree
    deleted_old_log_files = $deletedLogs
    map_retention = $mapRetention
    docker_system_df_before = $dockerBefore
    docker_system_df_after = $dockerAfter
    checks = $checks
}

$snapshotJson = $result | ConvertTo-Json -Depth 14 -Compress
$persistCommand = "import json,sys; from bankrotai.db import SessionLocal; from bankrotai.services.operations_status import record_operations_snapshot; p=json.loads(sys.stdin.buffer.read().decode('utf-8-sig')); s=SessionLocal(); record_operations_snapshot(s,'maintenance',p); s.commit(); s.close()"
$persistExitCode = 0
$persistOutput = @()
$previousErrorActionPreference = $ErrorActionPreference
try {
    $ErrorActionPreference = 'Continue'
    $persistOutput = @($snapshotJson | docker exec -i bankrotai-home-map-worker python -c $persistCommand 2>&1)
    $persistExitCode = $LASTEXITCODE
} catch {
    $persistExitCode = 1
    $persistOutput = @($_.Exception.Message)
} finally {
    $ErrorActionPreference = $previousErrorActionPreference
}
if ($persistExitCode -ne 0) {
    $persistDetails = ($persistOutput | Out-String).Trim()
    Write-Warning ("Could not persist maintenance snapshot for Operations UX; maintenance result remains valid. {0}" -f $persistDetails)
}
$global:LASTEXITCODE = 0

Write-MaintenanceReport -Report $result
if ($criticalFailures -gt 0) { exit 1 }
