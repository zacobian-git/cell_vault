"""Add email verification and Google login support

Revision ID: email_verification_update
Revises: c22347b7874a
Create Date: 2023-11-15 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'email_verification_update'
down_revision = 'c22347b7874a'
branch_labels = None
depends_on = None


def upgrade():
    # Add email verification fields to User table
    op.add_column('user', sa.Column('is_email_verified', sa.Boolean(), nullable=True, default=False))
    op.add_column('user', sa.Column('email_verified_at', sa.DateTime(), nullable=True))
    op.add_column('user', sa.Column('google_id', sa.String(length=100), nullable=True))
    op.create_unique_constraint('uq_user_google_id', 'user', ['google_id'])
    
    # Create OTPVerification table
    op.create_table('otp_verification',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('email', sa.String(length=120), nullable=False),
        sa.Column('otp', sa.String(length=10), nullable=False),
        sa.Column('purpose', sa.String(length=20), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    
    # Update existing users to have email_verified set to True
    op.execute("UPDATE user SET is_email_verified = True")


def downgrade():
    # Drop OTPVerification table
    op.drop_table('otp_verification')
    
    # Remove email verification fields from User table
    op.drop_constraint('uq_user_google_id', 'user', type_='unique')
    op.drop_column('user', 'google_id')
    op.drop_column('user', 'email_verified_at')
    op.drop_column('user', 'is_email_verified')