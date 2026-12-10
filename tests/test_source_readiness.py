from datetime import datetime, timezone
from bankrotai.services.source_readiness import build_source_readiness

def test_registered_pilot_is_not_parser_tested_or_production_ready():
 r=build_source_readiness(discovered=True,configured=False,registered=True,paused=False,retired=False)
 assert r["readiness_stage"]=="discovered"
 assert not r["readiness_evidence"]["parser_tested"]["verified"]
 assert not r["readiness_evidence"]["production_enabled"]["verified"]

def test_complete_run_proves_catalogue_only():
 at=datetime(2026,12,10,tzinfo=timezone.utc)
 r=build_source_readiness(discovered=True,configured=False,registered=True,paused=False,retired=False,last_complete_success_at=at)
 assert r["readiness_stage"]=="catalogue_verified"
 assert not r["readiness_evidence"]["detail_verified"]["verified"]

def test_invalid_timestamp_evidence_is_ignored():
 r=build_source_readiness(discovered=True,configured=False,registered=True,paused=False,retired=False,metadata_json={"readiness_evidence":{"canary_ready":{"verified_at":"yesterday","evidence":"run"}}})
 assert r["readiness_stage"]=="discovered"

def test_pause_and_retirement_override_config():
 assert build_source_readiness(discovered=True,configured=True,registered=True,paused=True,retired=False)["readiness_stage"]=="paused"
 assert build_source_readiness(discovered=True,configured=True,registered=True,paused=True,retired=True)["readiness_stage"]=="retired"
