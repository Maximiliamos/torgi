"""Cover the active map, GEO queue and expiry scans on PostgreSQL."""
from alembic import op

revision = "60b7c8d9e0f1"
down_revision = "5fa6b7c8d9e0"
branch_labels = None
depends_on = None

_INDEXES = {
    "ix_active_price_schedule": (
        "source_lots (id) WHERE is_active IS TRUE AND is_archived IS FALSE "
        "AND CAST(public_offer_schedule AS TEXT) NOT IN ('null','[]')"
    ),
    "ix_source_lifecycle_cover": (
        "source_lots (source_system, external_id) "
        "INCLUDE (source_status, is_active, is_archived)"
    ),
    "ix_processed_geo_active_cover": (
        "processed_lots (source_system, external_id) "
        "INCLUDE (id, auction_status, current_geo_lat, current_geo_lon, needs_geo_check, geo_input_hash, region_code, last_update) "
        "WHERE is_archived IS FALSE AND duplicate_of_id IS NULL "
        "AND (cadastral_number IS NOT NULL OR address IS NOT NULL)"
    ),
    "ix_geo_retry_cover": (
        "geo_failures (lot_id) "
        "INCLUDE (id, status, next_retry_at)"
    ),
    "ix_source_expiry_candidates": (
        "source_lots (id) "
        "WHERE is_active IS TRUE AND is_archived IS FALSE "
        "AND (source_status IN ('closed','completed','finished','cancelled','failed','expired') OR CAST(public_offer_schedule AS TEXT) NOT IN ('null','[]'))"
    ),
}


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    with op.get_context().autocommit_block():
        for name, definition in _INDEXES.items():
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {definition}")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    with op.get_context().autocommit_block():
        for name in reversed(_INDEXES):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
