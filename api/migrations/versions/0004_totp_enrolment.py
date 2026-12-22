"""Resumable TOTP enrolment: confirmation time and enrolment window per user

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-22 09:00:00
"""

from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('totp_confirmed_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('enrolment_expires_at', sa.DateTime(timezone=True), nullable=True))
    # Accounts created before this revision were only stored after their TOTP code was confirmed.
    op.execute("UPDATE users SET totp_confirmed_at = created_at WHERE totp_confirmed_at IS NULL")


def downgrade() -> None:
    # Unconfirmed accounts never logged in; drop them rather than turn them into usable ones.
    op.execute("DELETE FROM users WHERE totp_confirmed_at IS NULL")
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('enrolment_expires_at')
        batch_op.drop_column('totp_confirmed_at')
