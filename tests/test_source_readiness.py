from __future__ import annotations

from datetime import datetime, timezone

from bankrotai.services.source_readiness import build_source_readiness

VERIFIED_AT = "2026-12-11T00:00:00+00:00"
COMPLETE_AT = datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc)


def _metadata(*stages: str) -> dict:
    return {
        "readiness_evidence": {
            stage: {
                "verified_at": VERIFIED_AT,
                "evidence": f"verified artifact for {stage}",
                "verified_sha": "a" * 40,
            }
            for stage in stages
        }
    }


def _readiness(
    *,
    configured: bool = False,
    metadata_json: dict | None = None,
    last_complete_success_at=None,
    paused: bool = False,
    retired: bool = False,
    paused_setting_key: str | None = None,
    retired_setting_key: str | None = None,
    discovered: bool = True,
    registered: bool = True,
    deployed_sha: str | None = "a" * 40,
):
    return build_source_readiness(
        discovered=discovered,
        configured=configured,
        registered=registered,
        deployed_sha=deployed_sha,
        paused=paused,
        retired=retired,
        last_complete_success_at=last_complete_success_at,
        metadata_json=metadata_json,
        paused_setting_key=paused_setting_key,
        paused_setting_updated_at=COMPLETE_AT if paused_setting_key else None,
        retired_setting_key=retired_setting_key,
        retired_setting_updated_at=COMPLETE_AT if retired_setting_key else None,
    )


def test_registered_pilot_does_not_imply_parser_or_production_readiness():
    result = _readiness()

    assert result["readiness_stage"] == "discovered"
    assert result["readiness_evidence"]["discovered"]["verified"] is True
    assert result["readiness_evidence"]["detail_verified"]["verified"] is False
    assert result["readiness_evidence"]["parser_tested"]["verified"] is False
    assert result["readiness_evidence"]["canary_ready"]["verified"] is False
    assert result["readiness_evidence"]["production_enabled"]["verified"] is False


def test_configuration_alone_does_not_promote_source_to_production():
    result = _readiness(configured=True)

    assert result["readiness_stage"] == "discovered"
    assert result["readiness_evidence"]["production_enabled"]["configured"] is True
    assert result["readiness_evidence"]["production_enabled"]["verified"] is False
    assert "приёмки боевого развёртывания" in result["readiness_reason"]


def test_complete_source_run_proves_catalogue_stage_only():
    result = _readiness(last_complete_success_at=COMPLETE_AT)

    assert result["readiness_stage"] == "catalogue_verified"
    assert result["readiness_checked_at"] == COMPLETE_AT.isoformat()
    assert result["readiness_evidence"]["detail_verified"]["verified"] is False


def test_detail_stage_requires_complete_catalogue_and_timestamped_detail_evidence():
    evidence = _metadata("detail_verified")
    without_catalogue = _readiness(metadata_json=evidence)
    with_catalogue = _readiness(
        metadata_json=evidence,
        last_complete_success_at=COMPLETE_AT,
    )

    assert without_catalogue["readiness_stage"] == "discovered"
    assert without_catalogue["readiness_evidence"]["detail_verified"]["evidence_present"] is True
    assert without_catalogue["readiness_evidence"]["detail_verified"]["verified"] is False
    assert with_catalogue["readiness_stage"] == "detail_verified"


def test_parser_canary_and_production_stages_require_all_previous_evidence():
    metadata = _metadata(
        "detail_verified",
        "parser_tested",
        "canary_ready",
        "production_enabled",
    )
    result = _readiness(
        configured=True,
        metadata_json=metadata,
        last_complete_success_at=COMPLETE_AT,
    )

    assert result["readiness_stage"] == "production_enabled"
    assert result["readiness_checked_at"] == VERIFIED_AT
    for stage in ("detail_verified", "parser_tested", "canary_ready", "production_enabled"):
        assert result["readiness_evidence"][stage]["verified"] is True


def test_production_evidence_cannot_skip_detail_parser_or_canary_stages():
    result = _readiness(
        configured=True,
        metadata_json=_metadata("production_enabled"),
        last_complete_success_at=COMPLETE_AT,
    )

    assert result["readiness_stage"] == "catalogue_verified"
    assert result["readiness_evidence"]["production_enabled"]["evidence_present"] is True
    assert result["readiness_evidence"]["production_enabled"]["verified"] is False


def test_unparseable_or_unreferenced_stage_evidence_is_ignored():
    metadata = {
        "readiness_evidence": {
            "canary_ready": {"verified_at": "yesterday", "evidence": "run"},
            "detail_verified": {"verified_at": VERIFIED_AT, "evidence": ""},
        }
    }
    result = _readiness(metadata_json=metadata, last_complete_success_at=COMPLETE_AT)

    assert result["readiness_stage"] == "catalogue_verified"
    assert result["readiness_evidence"]["canary_ready"]["evidence_present"] is False
    assert result["readiness_evidence"]["detail_verified"]["verified"] is False


def test_manual_pause_and_retirement_require_explicit_setting_evidence():
    paused = _readiness(
        configured=True,
        paused=True,
        paused_setting_key="source_paused:cdtrf.ru",
    )
    retired = _readiness(
        configured=True,
        paused=True,
        retired=True,
        paused_setting_key="source_paused:cdtrf.ru",
        retired_setting_key="source_retired:cdtrf.ru",
    )

    assert paused["readiness_stage"] == "paused"
    assert paused["readiness_evidence"]["paused"]["evidence"] == "source_paused:cdtrf.ru"
    assert retired["readiness_stage"] == "retired"
    assert retired["readiness_evidence"]["retired"]["active"] is True

def test_parser_and_canary_stages_stop_at_the_last_fully_verified_transition():
    parser = _readiness(
        metadata_json=_metadata("detail_verified", "parser_tested"),
        last_complete_success_at=COMPLETE_AT,
    )
    canary = _readiness(
        metadata_json=_metadata("detail_verified", "parser_tested", "canary_ready"),
        last_complete_success_at=COMPLETE_AT,
    )

    assert parser["readiness_stage"] == "parser_tested"
    assert parser["readiness_evidence"]["canary_ready"]["verified"] is False
    assert canary["readiness_stage"] == "canary_ready"
    assert canary["readiness_evidence"]["canary_ready"]["verified"] is True


def test_timestamped_evidence_without_a_full_commit_sha_is_not_accepted():
    metadata = {
        "readiness_evidence": {
            "detail_verified": {
                "verified_at": VERIFIED_AT,
                "evidence": "detail identity sample",
                "verified_sha": "short-sha",
            }
        }
    }
    result = _readiness(
        metadata_json=metadata,
        last_complete_success_at=COMPLETE_AT,
    )

    assert result["readiness_stage"] == "catalogue_verified"
    assert result["readiness_evidence"]["detail_verified"]["evidence_present"] is False
    assert result["readiness_evidence"]["detail_verified"]["verified"] is False

def test_out_of_inventory_source_cannot_advance_catalogue_or_production():
    result = _readiness(
        discovered=False, configured=True, last_complete_success_at=COMPLETE_AT,
        metadata_json=_metadata("detail_verified", "parser_tested", "canary_ready", "production_enabled"),
    )
    assert result["readiness_stage"] is None
    assert not result["readiness_evidence"]["catalogue_verified"]["verified"]
    assert not result["readiness_evidence"]["production_enabled"]["verified"]


def test_production_requires_registered_connector_and_current_exact_sha():
    metadata = _metadata("detail_verified", "parser_tested", "canary_ready", "production_enabled")
    for registered, deployed_sha in ((False, "a" * 40), (True, "b" * 40), (True, None)):
        result = _readiness(
            registered=registered, deployed_sha=deployed_sha, configured=True,
            last_complete_success_at=COMPLETE_AT, metadata_json=metadata,
        )
        assert result["readiness_stage"] != "production_enabled"
        assert not result["readiness_evidence"]["production_enabled"]["verified"]


def test_production_cannot_reuse_canary_for_another_revision():
    metadata = _metadata("detail_verified", "parser_tested", "canary_ready", "production_enabled")
    metadata["readiness_evidence"]["canary_ready"]["verified_sha"] = "b" * 40
    result = _readiness(
        configured=True, last_complete_success_at=COMPLETE_AT, metadata_json=metadata,
    )
    assert not result["readiness_evidence"]["production_enabled"]["verified"]
