"""Trailing stops: how far the stop follows, and the highest price seen (plan v7)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-24 12:30:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0008'
down_revision: str | None = '0007'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('option_results', sa.Column('trail', sa.Float(), nullable=True))
    op.add_column('option_results', sa.Column('best', sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column('option_results', 'best')
    op.drop_column('option_results', 'trail')
