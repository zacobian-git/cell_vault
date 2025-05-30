"""empty message

Revision ID: 417e76203804
Revises: add_is_email_verified_column, email_verification_update
Create Date: 2025-05-02 12:25:00.908669

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '417e76203804'
down_revision = ('add_is_email_verified_column', 'email_verification_update')
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
