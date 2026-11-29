"""Add ApplicationOutcome model for outcome tracking

Revision ID: 90b200f443cf
Revises: 80a100e332be
Create Date: 2026-11-27 23:45:44.234630

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '90b200f443cf'
down_revision: Union[str, Sequence[str], None] = '80a100e332be'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Create application_outcomes table
    op.create_table(
        'application_outcomes',
        sa.Column('id', sa.Integer, primary_key=True, index=True),
        sa.Column('application_id', sa.Integer, sa.ForeignKey('applications.id'), nullable=False, index=True),
        sa.Column('user_id', sa.Integer, sa.ForeignKey('users.id'), nullable=False, index=True),
        sa.Column('source', sa.String(50), nullable=False, index=True),  # portal, adapter, etc.
        sa.Column('adapter', sa.String(50), nullable=True, index=True),
        sa.Column('schema_version', sa.String(20), nullable=True),
        sa.Column('stage', sa.String(50), nullable=False, index=True),  # acknowledgement, screening, interview, rejection, withdrawal, pending
        sa.Column('normalized_error_code', sa.String(100), nullable=True, index=True),
        sa.Column('retryable', sa.Boolean, nullable=False, default=False),
        sa.Column('attempt_count', sa.Integer, nullable=False, default=0),
        sa.Column('receipt_metadata_redacted', sa.JSON, nullable=True),
        sa.Column('outcome_metadata', sa.JSON, nullable=True),
        sa.Column('observed_at', sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table('application_outcomes')