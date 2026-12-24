# Isolated contract test: only stubs, no Docker, GitHub or production access.
$ErrorActionPreference = 'Stop'
$source = Join-Path (Split-Path $PSScriptRoot -Parent) 'scripts/home-ingestion-deploy-guard.ps1'
$tokens = $null
$parseErrors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile($source, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count -gt 0) { throw ($parseErrors | Out-String) }

$env:GITHUB_REF = 'refs/heads/main'
$env:GITHUB_REPOSITORY = 'example/repo'
$env:GITHUB_SHA = 'a' * 40
$env:GH_TOKEN = 'fake'
$env:WORKER_CONTAINER = 'bankrotai-home-ingestion-worker'
$env:IMAGE_NAME = 'bankrotai-home-api'
$env:GITHUB_ENV = [IO.Path]::GetTempFileName()
$global:HomeGuardWorker = ('c' * 64) + '|true|2026-12-24T00:00:00Z'
$global:HomeGuardImage = 'sha256:' + ('d' * 64)

function Invoke-RestMethod {
  param($Uri, $Headers, $TimeoutSec)
  if ($Uri -ne 'https://api.github.com/repos/example/repo/branches/main' -or $Headers.Authorization -ne 'Bearer fake') {
    throw 'Unexpected network request'
  }
  $sha = $env:GITHUB_SHA
  if ($global:HomeGuardProbeComplete -and $global:HomeGuardScenario -eq 'mainAdvance') { $sha = 'b' * 40 }
  return @{commit = @{sha = $sha}}
}
function git {
  param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Parts)
  if (($Parts -join ' ') -ne 'rev-parse HEAD') { throw 'Unexpected git call' }
  $global:LASTEXITCODE = 0
  return $env:GITHUB_SHA
}
function docker {
  param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Parts)
  $global:LASTEXITCODE = 0
  if ($Parts[0] -eq 'inspect' -and $Parts[-1] -eq $env:WORKER_CONTAINER) {
    if ($global:HomeGuardProbeComplete -and $global:HomeGuardScenario -eq 'workerChange') {
      return (('e' * 64) + '|true|2026-12-24T00:01:00Z')
    }
    return $global:HomeGuardWorker
  }
  if ($Parts[0] -eq 'image' -and $Parts[1] -eq 'inspect' -and $Parts[-1] -eq "${env:IMAGE_NAME}:${env:GITHUB_SHA}") {
    if ($global:HomeGuardProbeComplete -and $global:HomeGuardScenario -eq 'imageChange') {
      return ('sha256:' + ('f' * 64))
    }
    return $global:HomeGuardImage
  }
  throw 'Unexpected Docker command: no deployment operations may occur in guard'
}
function Start-Process {
  param($FilePath, $ArgumentList, $RedirectStandardInput, $RedirectStandardOutput, $RedirectStandardError,
        [switch]$PassThru, [switch]$NoNewWindow)
  if ($FilePath -ne 'docker.exe' -or ($ArgumentList -join ' ') -notmatch '^exec -i bankrotai-home-ingestion-worker python - --wait-seconds (0|1500)$' -or
      (Split-Path $RedirectStandardInput -Leaf) -ne 'home_ingestion_deploy_guard.py') {
    throw 'Unexpected probe subprocess'
  }
  $global:HomeGuardProbeComplete = $true
  [IO.File]::WriteAllText($RedirectStandardOutput, "NATIONWIDE_INGESTION_IDLE")
  [IO.File]::WriteAllText($RedirectStandardError, "")
  $code = 0
  if ($global:HomeGuardScenario -eq 'active') { $code = 2 }
  $process = [pscustomobject]@{ Handle = 1; Id = 12345; ExitCode = $code }
  $process | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value {
    param($milliseconds)
    return ($global:HomeGuardScenario -ne 'clientTimeout')
  }
  $process | Add-Member -MemberType ScriptMethod -Name Refresh -Value {}
  return $process
}
function Stop-Process {
  param($Id, [switch]$Force, $ErrorAction)
  if ($Id -ne 12345) { throw 'Only the fake read-only probe client may be stopped' }
  $global:HomeGuardClientStopped = $true
}
function Expect-Blocked($Scenario, $Expected, [switch]$Strict) {
  $global:HomeGuardScenario = $Scenario
  $global:HomeGuardProbeComplete = $false
  $caught = $false
  try {
    if ($Strict) { & $source -WaitSeconds 0 | Out-Null }
    else { & $source -WaitSeconds 1500 -RecordIdentity | Out-Null }
  } catch {
    if ($_.Exception.Message -notlike "*$Expected*") { throw }
    $caught = $true
  }
  if (-not $caught) { throw "Guard must reject $Scenario" }
}

try {
  $global:HomeGuardScenario = 'good'
  $global:HomeGuardProbeComplete = $false
  & $source -WaitSeconds 1500 -RecordIdentity | Out-Null
  $recorded = @(Get-Content $env:GITHUB_ENV)
  if ($recorded -notcontains "HOME_GUARD_WORKER=$global:HomeGuardWorker" -or $recorded -notcontains "HOME_GUARD_IMAGE=$global:HomeGuardImage") {
    throw 'Original worker and target image identity were not persisted for later strict gates'
  }
  $env:HOME_GUARD_WORKER = $global:HomeGuardWorker
  $env:HOME_GUARD_IMAGE = $global:HomeGuardImage

  Expect-Blocked 'mainAdvance' 'Main or checkout advanced'
  Expect-Blocked 'workerChange' 'changed during the guard'
  Expect-Blocked 'imageChange' 'changed during the guard'
  Expect-Blocked 'active' 'Production redeploy blocked' -Strict
  $global:HomeGuardClientStopped = $false
  Expect-Blocked 'clientTimeout' 'guard timed out'
  if (-not $global:HomeGuardClientStopped) { throw 'Read-only client timeout was not bounded' }
  $env:HOME_GUARD_WORKER = 'not-original'
  Expect-Blocked 'good' 'changed after the initial guard' -Strict
  if ($global:HomeGuardProbeComplete) { throw 'Changed worker must fail before invoking the probe' }
  Write-Output 'Home deployment guard stubs passed (no real Docker, network or worker replacement)'
} finally {
  Remove-Item -LiteralPath $env:GITHUB_ENV -Force -ErrorAction SilentlyContinue
}
