"""Add FailureCluster and CircuitBreakerState models for adaptive learning

Revision ID: a1c300f554df
Revises: 90b200f443cf
Create Date: 2026-11-27 23:45:44.234630

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1c300f554df'
down_revision: Union[str, Sequence[str], None] = '90b200f443cf'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Create failure_clusters table
    op.create_table(
        'failure_clusters',
        sa.Column('id', sa.Integer, primary_key=True, index=True),
        sa.Column('user_id', sa.Integer, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('portal', sa.String(50), nullable=False),
        sa.Column('schema_fingerprint', sa.String(64), nullable=False),
        sa.Column('stage', sa.String(50), nullable=False),
        sa.Column('error_code', sa.String(100), nullable=False),
        sa.Column('count', sa.Integer, nullable=False, default=1),
        sa.Column('first_seen', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_seen', sa.DateTime(timezone=True), nullable=False),
        sa.Column('sample_application_ids', sa.JSON, nullable=True),
        sa.Column('cluster_metadata', sa.JSON, nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), onupdate=sa.func.now()),
    )
    
    # Create circuit_breaker_states table
    op.create_table(
        'circuit_breaker_states',
        sa.Column('id', sa.Integer, primary_key=True, index=True),
        sa.Column('user_id', sa.Integer, sa.ForeignKey('users.id'), nullable=False),
        sa.Column('adapter', sa.String(50), nullable=False),
        sa.Column('state', sa.String(20), nullable=False, default='closed'),
        sa.Column('failure_count', sa.Integer, nullable=False, default=0),
        sa.Column('success_count', sa.Integer, nullable=False, default=0),
        sa.Column('last_failure_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_success_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('opened_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('failure_threshold', sa.Integer, nullable=False, default=5),
        sa.Column('recovery_timeout', sa.Integer, nullable=False, default=300),
        sa.Column('half_open_max_calls', sa.Integer, nullable=False, default=3),
        sa.Column('half_open_calls', sa.Integer, nullable=False, default=0),
        sa.Column('state_metadata', sa.JSON, nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), onupdate=sa.func.now()),
    )
    
    # Create unique index on user_id + adapter
    op.create_index('ix_circuit_breaker_states_user_adapter', 'circuit_breaker_states', ['user_id', 'adapter'], unique=True)


def downgrade() -> None:
    op.drop_index('ix_circuit_breaker_states_user_adapter', table_name='circuit_breaker_states')
    op.drop_table('circuit_breaker_states')
    op.drop_table('failure_clusters')