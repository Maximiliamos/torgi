from pathlib import Path


CI_WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


def test_npm_security_audits_are_bounded_retried_and_fail_closed() -> None:
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "audit_with_retry --omit=dev --audit-level=high" in workflow
    assert "for attempt in 1 2 3" in workflow
    assert "timeout 180 npm audit" in workflow
    assert 'if test "$attempt" -eq 3' in workflow
    assert "return 1" in workflow


def test_unpatched_dev_advisory_exception_is_exact_and_runtime_stays_strict() -> None:
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "audit_with_retry --omit=dev --audit-level=high" in workflow
    assert "npm audit --json --audit-level=high" in workflow
    assert "node --test scripts/check-build-audit.test.mjs" in workflow
    assert "| node scripts/check-build-audit.mjs" in workflow

def test_feature_branches_use_single_pull_request_ci_run() -> None:
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert 'push:\n    branches: [main]' in workflow
    assert 'pull_request:\n    branches: [main]' in workflow
    assert 'branches: ["**"]' not in workflow


def test_browser_system_dependency_timeout_controls_privileged_children() -> None:
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert 'sudo timeout --kill-after=30s 600 env "PATH=$PATH"' in workflow
    assert 'npx --no-install playwright install-deps chromium' in workflow
    assert 'timeout --kill-after=30s 300 npx playwright install chromium' in workflow
    assert 'DPkg::Lock::Timeout "180"' in workflow
    assert 'timeout 300 npx playwright install --with-deps chromium' not in workflow

def test_ubuntu_runner_mirrorlist_indirection_is_rewritten_to_https() -> None:
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    # Ubuntu 26.04 uses mirror+file indirection; editing ubuntu.sources alone
    # leaves the selected regional mirror on HTTP.
    assert workflow.count("if test -f /etc/apt/apt-mirrors.txt; then") == 1
    assert workflow.count(
        "sudo sed -i -E 's#http://#https://#g' /etc/apt/apt-mirrors.txt"
    ) == 1
    # Only the Playwright dependency job still runs on the 26.04 image and
    # needs the mirrorlist rewrite. Python/EGL jobs are pinned to 24.04.


def test_python_test_jobs_use_stable_ubuntu_24_04_for_egl_dependency() -> None:
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    sqlite_job = workflow.split("  sqlite-tests:", 1)[1].split("  migration-tests:", 1)[0]
    postgres_job = workflow.split("  postgres-tests:", 1)[1].split("  web:", 1)[0]
    assert "runs-on: ubuntu-24.04" in sqlite_job
    assert "runs-on: ubuntu-24.04" in postgres_job
    assert "apt-get install -y libegl1" in sqlite_job
    assert "apt-get install -y libegl1" in postgres_job
    assert "apt-mirrors.txt" not in sqlite_job
    assert "apt-mirrors.txt" not in postgres_job
