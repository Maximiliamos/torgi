"""Exercise the deployed PowerShell helper: casting a missing exit code yields zero."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize(("process_code", "expected"), [("$null", 255), ("7", 7), ("0", 0)])
def test_missing_migration_process_exit_code_cannot_skip_backup(process_code, expected):
    shell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not shell:
        pytest.skip("PowerShell runtime is required")
    workflow = Path(".github/workflows/home-secondary-deploy.yml").read_text(encoding="utf-8")
    helper = "function Invoke-BoundedDockerCommand {" + workflow.split(
        "function Invoke-BoundedDockerCommand {", 1
    )[1].split("          $photon =", 1)[0]
    stub = """
function Start-Process {
    param($FilePath, $ArgumentList, [switch]$PassThru, [switch]$NoNewWindow)
    $p = [pscustomobject]@{ ExitCode = CODE }
    $p | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value {
        param($Timeout)
        if ($null -ne $Timeout) { return $true }
    }
    $p | Add-Member -MemberType ScriptMethod -Name Refresh -Value {}
    return $p
}
""".replace("CODE", process_code)
    script = stub + helper + "\n$result = Invoke-BoundedDockerCommand -Arguments @('version') -TimeoutSeconds 1 -Label 'test'\nWrite-Output ('RESULT=' + $result)"
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=20, check=True)
    assert f"RESULT={expected}" in result.stdout.splitlines()


@pytest.mark.parametrize("code", [0, 7])
def test_real_windows_native_exit_code_is_preserved(code):
    shell = shutil.which("powershell.exe")
    if not shell:
        pytest.skip("Windows PowerShell runtime is required")
    workflow = Path(".github/workflows/home-secondary-deploy.yml").read_text(encoding="utf-8")
    helper = "function Invoke-BoundedDockerCommand {" + workflow.split(
        "function Invoke-BoundedDockerCommand {", 1
    )[1].split("          $photon =", 1)[0]
    stub = """
function Start-Process {
    param($FilePath, $ArgumentList, [switch]$PassThru, [switch]$NoNewWindow)
    Microsoft.PowerShell.Management\\Start-Process -FilePath $env:ComSpec -ArgumentList '/c', 'exit', 'CODE' -PassThru -NoNewWindow
}
""".replace("CODE", str(code))
    script = stub + helper + "\n$result = Invoke-BoundedDockerCommand -Arguments @('version') -TimeoutSeconds 5 -Label 'native-test'\nWrite-Output ('RESULT=' + $result)"
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=20, check=True)
    assert f"RESULT={code}" in result.stdout.splitlines()
