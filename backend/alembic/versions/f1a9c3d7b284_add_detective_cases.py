"""add detective cases

Revision ID: f1a9c3d7b284
Revises: e7c4a2f9d531
Create Date: 2026-12-26 10:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = 'f1a9c3d7b284'
down_revision = 'e7c4a2f9d531'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'detective_cases',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('course_id', sa.Integer(), nullable=True),
        sa.Column('page_id', sa.Integer(), nullable=True),
        sa.Column('source', sa.String(length=10), nullable=False),
        sa.Column('language', sa.String(length=12), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('progress', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('points_enabled', sa.Boolean(), nullable=False),
        sa.Column('points_awarded', sa.Integer(), nullable=False),
        sa.Column('mistakes', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['course_id'], ['courses.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['page_id'], ['pages.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_detective_cases_user_id'), 'detective_cases', ['user_id'], unique=False)
    op.create_index(op.f('ix_detective_cases_course_id'), 'detective_cases', ['course_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_detective_cases_course_id'), table_name='detective_cases')
    op.drop_index(op.f('ix_detective_cases_user_id'), table_name='detective_cases')
    op.drop_table('detective_cases')
