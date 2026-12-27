"""Seed the dedicated Yandex Geo quota ledger without resetting existing state."""
from alembic import op
import sqlalchemy as sa

revision = "73e0f1a2b3c4"
down_revision = "72d9e0f1a2b3"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.get_bind().execute(sa.text(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (:key, :value, CURRENT_TIMESTAMP) ON CONFLICT (key) DO NOTHING"),
        {"key": "yandex_geocoder_quota_v1",
         "value": '{"attempts":[],"cooldown_until":0,"owner":null,"lease_until":0}'})

def downgrade() -> None:
    # Preserve the ledger and holds on downgrade.
    pass
