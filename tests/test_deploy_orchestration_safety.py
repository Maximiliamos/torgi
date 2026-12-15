"""Static guards for exact-SHA production deployment orchestration."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_cloudflare_waits_for_exact_home_deploy_and_fails_fast() -> None:
    workflow = (ROOT / ".github/workflows/cloudflare-edge-deploy.yml").read_text(
        encoding="utf-8"
    )
    permissions = workflow.split("permissions:", 1)[1].split("concurrency:", 1)[0]
    assert "actions: read" in permissions

    start = workflow.index("- name: Verify staged home API before changing canonical edge")
    end = workflow.index("- name: Deploy Pages release", start)
    gate = workflow[start:end]
    assert "GH_TOKEN" in gate
    assert "actions/runs?head_sha=$GITHUB_SHA" in gate
    assert "Deploy home secondary origin" in gate
    assert "conclusion" in gate
    assert "Cloudflare was not changed" in gate
    assert gate.index("Exact-SHA Home deployment") < gate.index(
        "for attempt in $(seq 1 720)"
    )


def test_regru_failure_diagnostics_skip_when_ssh_identity_was_not_prepared() -> None:
    workflow = (ROOT / ".github/workflows/regru-deploy.yml").read_text(
        encoding="utf-8"
    )
    start = workflow.index("- name: Collect safe deployment diagnostics")
    end = workflow.index("- name: Verify public health endpoints", start)
    diagnostics = workflow[start:end]
    assert "set -euo pipefail" in diagnostics
    assert '[[ ! -s "$HOME/.ssh/regru_deploy"' in diagnostics
    assert '|| ! -s "$HOME/.ssh/known_hosts.deploy"' in diagnostics
    assert "diagnostics skipped" in diagnostics


def test_quality_and_acceptance_find_home_even_after_many_unrelated_runs() -> None:
    for name in ("p1-data-quality", "p11-production-acceptance"):
        workflow = (ROOT / f".github/workflows/{name}.yml").read_text(encoding="utf-8")
        gate = workflow.split("wait-home-deploy:", 1)[1].split("needs:", 1)[0]
        assert "/actions/workflows/home-secondary-deploy.yml/runs?head_sha=$GITHUB_SHA&" in gate
        assert "Deploy home secondary origin" in gate
        assert "completed:success" in gate
        assert "completed:failure" in gate
