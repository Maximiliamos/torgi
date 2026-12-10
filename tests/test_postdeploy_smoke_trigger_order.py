from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_public_web_smoke_waits_for_regru_after_cloudflare_convergence() -> None:
    workflow = (ROOT / ".github/workflows/public-web-smoke.yml").read_text(encoding="utf-8")
    assert "workflows: [Deploy WEB and API to REG.RU]" in workflow
    assert "workflows: [Deploy Cloudflare edge proxy]" not in workflow


def test_production_functional_audit_waits_for_regru_after_cloudflare_convergence() -> None:
    workflow = (ROOT / ".github/workflows/production-functional.yml").read_text(encoding="utf-8")
    assert "workflows: [Deploy WEB and API to REG.RU]" in workflow
    assert "workflows: [Deploy Cloudflare edge proxy]" not in workflow
    assert "github.event.workflow_run.head_branch == 'main'" in workflow
