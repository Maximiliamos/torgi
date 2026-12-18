param(
  [string]$Evidence = '.artifacts/finish/reports-fresh-details.json',
  [string]$Output = '.artifacts/finish/repair-preview.json',
  [ValidateRange(1, 2147483647)][int]$FirstReport = 1,
  [ValidateRange(1, 2147483647)][int]$LastReport = 44,
  [string]$SQLiteCopy,
  [switch]$PostgresEnv,
  [string]$Python = 'python'
)
$ErrorActionPreference = 'Stop'
if ($FirstReport -gt $LastReport) { throw 'FirstReport cannot exceed LastReport' }
if (([bool]$SQLiteCopy) -eq ([bool]$PostgresEnv)) {
    throw 'Specify exactly one: -SQLiteCopy or -PostgresEnv (approved read-only role)'
}
$root = Split-Path $PSScriptRoot -Parent
$env:PYTHONPATH = (Join-Path $root 'src')
$cli = @(
    (Join-Path $root 'scripts/preview_reported_lot_repair.py'),
    '--evidence', $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Evidence),
    '--first-report', [string]$FirstReport, '--last-report', [string]$LastReport
)
if ($SQLiteCopy) {
    $cli += @('--sqlite-copy', $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($SQLiteCopy))
} else {
    $cli += '--postgres-env'
}
$result = & $Python @cli
if ($LASTEXITCODE -ne 0) { throw 'Read-only exact report preview failed' }
$result | Set-Content -LiteralPath $Output -Encoding utf8
Write-Output "Read-only repair preview saved: $Output"
