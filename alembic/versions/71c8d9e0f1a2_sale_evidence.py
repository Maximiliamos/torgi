"""Add an append-only catalogue journal and isolated object resolution queue."""
from alembic import op
import sqlalchemy as sa

revision = "71c8d9e0f1a2"
down_revision = "60b7c8d9e0f1"
branch_labels = depends_on = None


def upgrade():
    op.create_table("sale_pages",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("run_id", sa.String(100), nullable=False),
        sa.Column("source", sa.String(50), nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("observed_at", sa.DateTime, nullable=False),
        sa.Column("evidence", sa.JSON, nullable=False),
        sa.UniqueConstraint("run_id", "source", "ordinal", name="uq_sale_page"))
    op.create_table("sale_object_work",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("source", sa.String(50), nullable=False),
        sa.Column("external_id", sa.String(100), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("state", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("facts", sa.JSON, nullable=False),
        sa.Column("resolution", sa.JSON, nullable=False),
        sa.UniqueConstraint("source", "external_id", name="uq_sale_object_work"))
    op.create_index("ix_sale_work_queue", "sale_object_work", ["state", "updated_at"])


def downgrade():
    op.drop_table("sale_object_work")
    op.drop_table("sale_pages")
