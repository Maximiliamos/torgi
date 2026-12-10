from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "home-runner-network-diagnostics.ps1"
WORKFLOW = ROOT / ".github" / "workflows" / "home-runner-network-diagnostics.yml"


def test_runner_diagnostics_extract_scalar_ip_from_cim_address_objects() -> None:
    for source in (SCRIPT.read_text(encoding="utf-8"), WORKFLOW.read_text(encoding="utf-8")):
        assert "function ConvertTo-IpAddressString" in source
        assert "$Address.PSObject.Properties['IPAddress']" in source
        assert "return [string]$ipAddressProperty.Value" in source
        assert "ConvertTo-IpAddressString -Address $tcp.SourceAddress" in source
        assert "[string]$tcp.SourceAddress" not in source


def test_runner_diagnostics_persist_both_local_and_remote_ip_addresses() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    workflow = WORKFLOW.read_text(encoding="utf-8")

    script_source = (
        "source_address = if ($tcp) { "
        "ConvertTo-IpAddressString -Address $tcp.SourceAddress } else { $null }"
    )
    script_remote = (
        "remote_address = if ($tcp) { "
        "ConvertTo-IpAddressString -Address $tcp.RemoteAddress } else { $null }"
    )
    assert script_source in script
    assert script_remote in script
    assert "source_address = ConvertTo-IpAddressString -Address $tcp.SourceAddress" in workflow
    assert "remote_address = ConvertTo-IpAddressString -Address $tcp.RemoteAddress" in workflow



def test_runner_health_fails_closed_when_service_is_not_running() -> None:
    for source in (SCRIPT.read_text(encoding="utf-8"), WORKFLOW.read_text(encoding="utf-8")):
        assert "$runnerServiceHealthy = [bool]($service -and $service.Status -eq 'Running')" in source
        assert "healthy = $failed.Count -eq 0 -and $runnerServiceHealthy" in source
        assert "runner_service_healthy = $runnerServiceHealthy" in source
        assert "if ($failed.Count -gt 0 -or -not $runnerServiceHealthy)" in source
