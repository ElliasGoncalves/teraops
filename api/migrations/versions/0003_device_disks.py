"""Physical disks per device, keyed by the agent's stable disk id

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-21 09:00:00
"""

from alembic import op
import sqlalchemy as sa



revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'device_disks',
        sa.Column('device_id', sa.String(length=40), nullable=False),
        sa.Column('disk_id', sa.String(length=24), nullable=False),
        sa.Column('name', sa.String(length=32), nullable=False),
        sa.Column('model', sa.String(length=80), nullable=False),
        sa.Column('serial', sa.String(length=80), nullable=False),
        sa.Column('wwn', sa.String(length=64), nullable=False),
        sa.Column('id_source', sa.String(length=10), nullable=False),
        sa.Column('size_bytes', sa.Float(), nullable=False),
        sa.Column('disk_type', sa.String(length=10), nullable=False),
        sa.Column('transport', sa.String(length=10), nullable=False),
        sa.Column('mounts', sa.JSON(), nullable=False),
        sa.Column('smart', sa.JSON(), nullable=False),
        sa.Column('smart_ok_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('first_seen_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['device_id'], ['devices.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('device_id', 'disk_id'),
    )


def downgrade() -> None:
    op.drop_table('device_disks')
