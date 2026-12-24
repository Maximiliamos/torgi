param(
  [ValidateRange(0,1500)][int]$WaitSeconds = 0,
  [switch]$RecordIdentity
)
$ErrorActionPreference = 'Stop'

function Get-HomeDeployIdentity {
  if ($env:GITHUB_REF -ne 'refs/heads/main' -or -not $env:GH_TOKEN) {
    throw 'Only an authenticated exact main release may deploy Home'
  }
  $head = (Invoke-RestMethod -Uri "https://api.github.com/repos/$env:GITHUB_REPOSITORY/branches/main" -Headers @{Authorization="Bearer $env:GH_TOKEN";Accept="application/vnd.github+json"} -TimeoutSec 15).commit.sha
  $checkout = @(git rev-parse HEAD)
  if ($LASTEXITCODE -ne 0 -or $checkout.Count -ne 1 -or $checkout[0] -ne $env:GITHUB_SHA -or $head -ne $env:GITHUB_SHA) {
    throw 'Main or checkout advanced; refusing obsolete Home deployment'
  }
  $worker = @(docker inspect --format '{{.Id}}|{{.State.Running}}|{{.State.StartedAt}}' $env:WORKER_CONTAINER)
  if ($LASTEXITCODE -ne 0 -or $worker.Count -ne 1 -or $worker[0] -notmatch '^[0-9a-f]{64}\|true\|[^|]+$') {
    throw 'Cannot prove nationwide ingestion is idle: canonical worker unavailable'
  }
  $image = @(docker image inspect --format '{{.Id}}' "${env:IMAGE_NAME}:${env:GITHUB_SHA}")
  if ($LASTEXITCODE -ne 0 -or $image.Count -ne 1 -or $image[0] -notmatch '^sha256:[0-9a-f]{64}$') {
    throw 'Exact built Home target image is unavailable'
  }
  return @{ Worker = $worker[0]; Image = $image[0] }
}

$before = Get-HomeDeployIdentity
if (-not $RecordIdentity) {
  if (-not $env:HOME_GUARD_WORKER -or -not $env:HOME_GUARD_IMAGE -or
      $before.Worker -ne $env:HOME_GUARD_WORKER -or $before.Image -ne $env:HOME_GUARD_IMAGE) {
    throw 'Protected Home worker or target image changed after the initial guard'
  }
}
$probePath = Join-Path $PSScriptRoot 'home_ingestion_deploy_guard.py'
$stdoutPath = [IO.Path]::GetTempFileName()
$stderrPath = [IO.Path]::GetTempFileName()
try {
  Write-Host "Read-only Home durable-run gate (wait bound $WaitSeconds seconds)"
  # Only the read-only docker client is terminated if it overruns its deadline.
  # Never stop/restart the worker, clear leases, or alter Celery/Redis state.
  $probe = Start-Process -FilePath 'docker.exe' -ArgumentList @('exec','-i',$env:WORKER_CONTAINER,'python','-','--wait-seconds',"$WaitSeconds") -RedirectStandardInput $probePath -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath -PassThru -NoNewWindow
  $null = $probe.Handle
  if (-not $probe.WaitForExit(($WaitSeconds + 45) * 1000)) {
    Stop-Process -Id $probe.Id -Force -ErrorAction SilentlyContinue
    throw 'Read-only Home guard timed out; existing worker was left running'
  }
  $probe.WaitForExit()
  $probe.Refresh()
  $output = @(Get-Content -LiteralPath $stdoutPath)
  $output | ForEach-Object { Write-Output $_ }
  Get-Content -LiteralPath $stderrPath | ForEach-Object { Write-Output $_ }
  if ($null -eq $probe.ExitCode -or $probe.ExitCode -ne 0 -or -not ($output -contains 'NATIONWIDE_INGESTION_IDLE')) {
    throw 'Production redeploy blocked until durable nationwide ingestion is terminal'
  }
  $after = Get-HomeDeployIdentity
  if ($after.Worker -ne $before.Worker -or $after.Image -ne $before.Image) {
    throw 'Protected Home worker or target image changed during the guard'
  }
  if ($RecordIdentity) {
    @("HOME_GUARD_WORKER=$($after.Worker)", "HOME_GUARD_IMAGE=$($after.Image)") |
      Out-File -FilePath $env:GITHUB_ENV -Encoding utf8 -Append
  }
} finally {
  Remove-Item -LiteralPath $stdoutPath,$stderrPath -Force -ErrorAction SilentlyContinue
}
