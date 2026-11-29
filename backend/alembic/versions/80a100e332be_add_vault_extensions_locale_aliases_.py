"""Add vault extensions: locale, aliases, source_fact_ids, verified_at; add form_schema_hash to applications

Revision ID: 80a100e332be
Revises: 
Create Date: 2026-11-27 23:45:44.234630

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '80a100e332be'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Add new columns to applicant_answer_policies
    op.add_column('applicant_answer_policies', sa.Column('locale', sa.String(10), nullable=True))
    op.add_column('applicant_answer_policies', sa.Column('aliases', sa.JSON(), nullable=True))
    op.add_column('applicant_answer_policies', sa.Column('source_fact_ids', sa.JSON(), nullable=True))
    op.add_column('applicant_answer_policies', sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True))
    
    # Add index for locale
    op.create_index('ix_applicant_answer_policies_locale', 'applicant_answer_policies', ['locale'])
    
    # Add form_schema_hash to applications
    op.add_column('applications', sa.Column('form_schema_hash', sa.String(64), nullable=True))
    op.create_index('ix_applications_form_schema_hash', 'applications', ['form_schema_hash'])


def downgrade() -> None:
    # Remove columns from applications
    op.drop_index('ix_applications_form_schema_hash', table_name='applications')
    op.drop_column('applications', 'form_schema_hash')
    
    # Remove columns from applicant_answer_policies
    op.drop_index('ix_applicant_answer_policies_locale', table_name='applicant_answer_policies')
    op.drop_column('applicant_answer_policies', 'verified_at')
    op.drop_column('applicant_answer_policies', 'source_fact_ids')
    op.drop_column('applicant_answer_policies', 'aliases')
    op.drop_column('applicant_answer_policies', 'locale')