"""Sensex options watcher: candles, calls, results and prices followed (plan v6)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-22 22:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0006'
down_revision: str | None = '0005'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'index_candles',
        sa.Column('at', sa.DateTime(), nullable=False),
        *[sa.Column(c, sa.Float(), nullable=False) for c in ('open', 'high', 'low', 'close')],
        sa.Column('source', sa.String(length=8), nullable=False),
        sa.PrimaryKeyConstraint('at'),
    )
    op.create_table(
        'watch_days',
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('last_seen', sa.DateTime(), nullable=False),
        sa.Column('state', sa.String(length=12), nullable=False),
        sa.Column('detail', sa.Text(), nullable=False),
        sa.Column('spot', sa.Float(), nullable=True),
        sa.Column('market', sa.String(length=8), nullable=False),
        sa.Column('summary_sent', sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint('day'),
    )
    op.create_table(
        'option_calls',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('called_at', sa.DateTime(), nullable=False),
        sa.Column('strategy', sa.String(length=16), nullable=False),
        sa.Column('rules_version', sa.String(length=16), nullable=False),
        sa.Column('side', sa.String(length=4), nullable=False),
        sa.Column('symbol', sa.String(length=40), nullable=False),
        sa.Column('strike', sa.Float(), nullable=False),
        sa.Column('expiry', sa.Date(), nullable=False),
        sa.Column('lot_size', sa.Integer(), nullable=False),
        sa.Column('lots', sa.Integer(), nullable=False),
        sa.Column('spot', sa.Float(), nullable=False),
        sa.Column('price', sa.Float(), nullable=False),
        sa.Column('skip_above', sa.Float(), nullable=False),
        sa.Column('candle_minutes', sa.Integer(), nullable=False),
        sa.Column('why', sa.JSON(), nullable=False),
        sa.Column('marks', sa.JSON(), nullable=False),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('market', sa.String(length=8), nullable=False),
        sa.Column('alerted', sa.Boolean(), nullable=False),
        sa.Column('ai_agrees', sa.Boolean(), nullable=True),
        sa.Column('ai_market', sa.String(length=8), nullable=True),
        sa.Column('ai_reason', sa.Text(), nullable=False),
        sa.Column('ai_model', sa.String(length=64), nullable=True),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('entry_price', sa.Float(), nullable=True),
        sa.Column('entry_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_option_calls_day', 'option_calls', ['day'], unique=False)
    op.create_table(
        'option_results',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('call_id', sa.Integer(), nullable=False),
        sa.Column('plan', sa.String(length=24), nullable=False),
        sa.Column('is_main', sa.Boolean(), nullable=False),
        sa.Column('target', sa.Float(), nullable=False),
        sa.Column('stop', sa.Float(), nullable=False),
        sa.Column('exit_price', sa.Float(), nullable=True),
        sa.Column('exit_at', sa.DateTime(), nullable=True),
        sa.Column('reason', sa.String(length=8), nullable=True),
        sa.Column('net', sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(['call_id'], ['option_calls.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('call_id', 'plan'),
    )
    op.create_index('ix_option_results_call_id', 'option_results', ['call_id'], unique=False)
    op.create_table(
        'option_ticks',
        sa.Column('call_id', sa.Integer(), nullable=False),
        sa.Column('at', sa.DateTime(), nullable=False),
        sa.Column('bid', sa.Float(), nullable=False),
        sa.Column('ask', sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(['call_id'], ['option_calls.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('call_id', 'at'),
    )


def downgrade() -> None:
    op.drop_table('option_ticks')
    op.drop_index('ix_option_results_call_id', table_name='option_results')
    op.drop_table('option_results')
    op.drop_index('ix_option_calls_day', table_name='option_calls')
    op.drop_table('option_calls')
    op.drop_table('watch_days')
    op.drop_table('index_candles')
