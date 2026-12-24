"""Provision one durable Electro public quota ledger; never reset an existing ledger."""
from datetime import datetime, timezone
import json
from alembic import op
import sqlalchemy as sa

revision = "72d9e0f1a2b3"
down_revision = "71c8d9e0f1a2"
branch_labels = None
depends_on = None

_KEY = "electro_torgi_provider_quota_v1"



def upgrade() -> None:
    # Prior request history may be unknown. Wait one entire rolling window
    # before admitting first traffic, rather than inventing a zero count.
    value = json.dumps({
        "active": None, "attempts": [], "refused_at": None,
        "retry_until": datetime.now(timezone.utc).timestamp() + 86400,
    })
    op.get_bind().execute(
        sa.text("INSERT INTO app_settings (key, value, updated_at) VALUES (:key, :value, CURRENT_TIMESTAMP) ON CONFLICT (key) DO NOTHING"),
        {"key": _KEY, "value": value},
    )


def downgrade() -> None:
    # Preserve reservations/holds across downgrade and subsequent upgrade.
    pass

