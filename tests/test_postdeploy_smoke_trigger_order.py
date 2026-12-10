from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_public_web_smoke_waits_for_regru_after_cloudflare_convergence() -> None:
    workflow = (ROOT / ".github/workflows/public-web-smoke.yml").read_text(encoding="utf-8")
    assert "workflows: [Deploy WEB and API to REG.RU]" in workflow
    assert "workflows: [Deploy Cloudflare edge proxy]" not in workflow


def test_production_functional_audit_runs_after_public_web_smoke():
    workflow = (ROOT / ".github/workflows/production-functional.yml").read_text(encoding="utf-8")
    assert "workflows: [Public WEB smoke]" in workflow
    assert "workflows: [Deploy Cloudflare edge proxy]" not in workflow
    assert "github.event.workflow_run.head_branch == 'main'" in workflow


def test_etp_s5_runs_after_final_functional_and_manual_acceptance():
    workflow = (ROOT / ".github/workflows/etp-s5-canary-readiness.yml").read_text(encoding="utf-8")
    assert '      - "Production functional reliability"' in workflow
    assert '      - "P11 production acceptance"' in workflow
    assert '      - "Deploy WEB and API to REG.RU"' not in workflow
    assert '      - "Production reliability"' not in workflow
