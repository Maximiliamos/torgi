# Execute the actual workflow cadence step in a child shell with a native fake
# Docker CLI, fixture files and the GitHub Actions PowerShell exit-code wrapper.
# No production paths, Docker or network are used.
$ErrorActionPreference = 'Stop'
$workflow = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot '../.github/workflows/phase3-lite-backup.yml')
$section = ($workflow -split '(?m)^      - name: Decide whether the 48-hour backup is due\r?\n', 2)[1]
$section = ($section -split '(?m)^      - name: Recover and verify Docker engine before PostgreSQL backup\r?\n', 2)[0]
$body = ($section -split '(?m)^        run: \|\r?\n', 2)[1] -replace '(?m)^          ', ''
if (-not $body -or -not $body.Contains('C:\BankrotAI\storage\dr-backups')) {
    throw 'Cadence fixture could not isolate the real workflow step'
}

$windowsHost = $env:OS -eq 'Windows_NT'
$shell = if ($windowsHost) { (Get-Command powershell.exe).Source } else { (Get-Command pwsh).Source }
$fixture = Join-Path ([IO.Path]::GetTempPath()) ('backup-cadence-' + [guid]::NewGuid().ToString('N'))
$originalPath = $env:PATH
New-Item -ItemType Directory -Path $fixture | Out-Null
try {
    $shim = Join-Path $fixture 'bin'
    New-Item -ItemType Directory -Path $shim | Out-Null
    if ($windowsHost) {
        $docker = Join-Path $shim 'docker.cmd'
        Set-Content -LiteralPath $docker -Encoding ascii -Value @'
@echo off
if defined MOCK_SCHEMA echo %MOCK_SCHEMA%
exit /b %MOCK_SCHEMA_EXIT%
'@
    } else {
        $docker = Join-Path $shim 'docker'
        Set-Content -LiteralPath $docker -Encoding ascii -Value @'
#!/bin/sh
if [ -n "$MOCK_SCHEMA" ]; then printf '%s\n' "$MOCK_SCHEMA"; fi
exit "$MOCK_SCHEMA_EXIT"
'@
        & chmod +x $docker
        if ($LASTEXITCODE -ne 0) { throw 'Fixture chmod failed' }
    }
    $env:PATH = $shim + [IO.Path]::PathSeparator + $originalPath
    if ((Get-Command docker).Source -ne $docker) { throw 'Unexpected Docker command' }

    function Test-Cadence {
        param(
            [string]$Name, [int]$ProbeExit, [string]$Schema,
            [string]$ExpectedDue, [int]$Age = 1,
            [string]$Restore = 'passed', [switch]$Force,
            [switch]$BadOutput, [switch]$BadChecksum, [switch]$MissingDump
        )
        $root = Join-Path $fixture $Name
        New-Item -ItemType Directory -Path $root | Out-Null
        $dump = Join-Path $root 'bankrotai-test.dump'
        $metadata = Join-Path $root 'bankrotai-test.json'
        Set-Content -LiteralPath $dump -Value 'fixture data'
        @{
            backup_file = $dump
            restore_verification = $Restore
            source_schema_revision = 'test-head'
            restored_schema_revision = 'test-head'
            sha256 = (Get-FileHash -LiteralPath $dump -Algorithm SHA256).Hash
        } | ConvertTo-Json | Set-Content -LiteralPath $metadata
        if ($BadChecksum) { Set-Content -LiteralPath $dump -Value 'changed fixture data' }
        if ($MissingDump) { Remove-Item -LiteralPath $dump }
        (Get-Item -LiteralPath $metadata).LastWriteTimeUtc = [DateTime]::UtcNow.AddHours(-$Age)
        $env:RUNNER_TEMP = $root
        $env:GITHUB_OUTPUT = if ($BadOutput) { $root } else { Join-Path $root 'output.txt' }
        $env:MOCK_SCHEMA_EXIT = [string]$ProbeExit
        $env:MOCK_SCHEMA = $Schema

        $event = if ($Force) { 'workflow_dispatch' } else { 'schedule' }
        $forceValue = if ($Force) { 'true' } else { 'false' }
        $script = $body.Replace('C:\BankrotAI\storage\dr-backups', $root.Replace("'", "''"))
        $script = $script.Replace('${{ github.event_name }}', $event)
        $script = $script.Replace('${{ inputs.force }}', $forceValue)
        # Match Actions' default powershell wrapper: failures must propagate,
        # but a handled probe failure must not abort the following recovery step.
        $script = '$ErrorActionPreference = ''Stop''' + "`n" + $script + "`n" +
            'if ((Test-Path -LiteralPath variable:\LASTEXITCODE)) { exit $LASTEXITCODE }'
        $scriptPath = Join-Path $root 'cadence.ps1'
        Set-Content -LiteralPath $scriptPath -Value $script -Encoding utf8
        $oldPreference = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $output = @(& $shell -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $scriptPath 2>&1)
            $exitCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $oldPreference
        }
        if ($BadOutput) {
            if ($exitCode -eq 0) { throw "$Name accepted a failed output write" }
            Write-Output "PASS $Name (real failure remains nonzero)"
            return
        }
        if ($exitCode -ne 0) { throw "$Name exited $exitCode before recovery: $output" }
        $decision = @(Get-Content -LiteralPath $env:GITHUB_OUTPUT)
        if ($decision -notcontains "due=$ExpectedDue") { throw "$Name wrong decision: $decision" }
        $reused = Test-Path -LiteralPath (Join-Path $root 'phase3-backup-result.json')
        if ($reused -ne ($ExpectedDue -eq 'false')) { throw "$Name incorrect reuse" }
        Write-Output "PASS $Name (due=$ExpectedDue)"
    }

    Test-Cadence -Name failed_native_probe -ProbeExit 1 -Schema '' -ExpectedDue true
    Test-Cadence -Name failed_probe_with_output -ProbeExit 1 -Schema 'test-head' -ExpectedDue true
    Test-Cadence -Name blank_schema -ProbeExit 0 -Schema '' -ExpectedDue true
    Test-Cadence -Name fresh_matching -ProbeExit 0 -Schema test-head -ExpectedDue false
    Test-Cadence -Name wrong_schema -ProbeExit 0 -Schema other-head -ExpectedDue true
    Test-Cadence -Name stale -ProbeExit 0 -Schema test-head -ExpectedDue true -Age 47
    Test-Cadence -Name unverified -ProbeExit 0 -Schema test-head -ExpectedDue true -Restore failed
    Test-Cadence -Name corrupt_dump -ProbeExit 0 -Schema test-head -ExpectedDue true -BadChecksum
    Test-Cadence -Name missing_dump -ProbeExit 0 -Schema test-head -ExpectedDue true -MissingDump
    Test-Cadence -Name forced -ProbeExit 0 -Schema test-head -ExpectedDue true -Force
    Test-Cadence -Name bad_output -ProbeExit 0 -Schema test-head -ExpectedDue true -Force -BadOutput
} finally {
    $env:PATH = $originalPath
    Remove-Item -LiteralPath $fixture -Recurse -Force
}

# The last case intentionally exits nonzero. All assertions and cleanup have
# passed here; do not let the outer Actions wrapper propagate that test exit.
exit 0
