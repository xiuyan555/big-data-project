"""add email delivery table

Revision ID: 710999d8b353
Revises: eb3c6cd25ea4
"""
from alembic import op
import sqlalchemy as sa


revision = '710999d8b353'
down_revision = 'eb3c6cd25ea4'
branch_labels = None
depends_on = None

email_status = sa.Enum('pending', 'accepted', 'delivered', 'failed', 'unknown', name='emailstatus')


def upgrade():
    context = op.get_context()
    inspector = None
    if context.dialect.name == 'sqlite' and not context.as_sql:
        # SQLite may keep successful DDL from a failed attempt at this revision.
        inspector = sa.inspect(op.get_bind())

    if inspector is None or not inspector.has_table('email_deliveries'):
        op.create_table(
            'email_deliveries',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('idempotency_key', sa.String(length=255), nullable=False),
            sa.Column('status', email_status, nullable=False),
            sa.Column('error_message', sa.String(length=500), nullable=True),
            sa.Column('retry_count', sa.Integer(), nullable=False),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        )

    existing_indexes = set()
    existing_columns = set()
    if inspector is not None:
        existing_indexes = {index['name'] for index in inspector.get_indexes('email_deliveries')}
        existing_columns = {column['name'] for column in inspector.get_columns('users')}

    for column, unique in (('idempotency_key', True), ('user_id', False)):
        index_name = op.f(f'ix_email_deliveries_{column}')
        if index_name not in existing_indexes:
            op.create_index(index_name, 'email_deliveries', [column], unique=unique)

    user_email_columns = (
        sa.Column('email', sa.String(length=255), nullable=True),
        sa.Column('email_verified', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('email_opt_in', sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    for column in user_email_columns:
        if column.name not in existing_columns:
            op.add_column('users', column)


def downgrade():
    op.drop_column('users', 'email_opt_in')
    op.drop_column('users', 'email_verified')
    op.drop_column('users', 'email')
    op.drop_index(op.f('ix_email_deliveries_user_id'), table_name='email_deliveries')
    op.drop_index(op.f('ix_email_deliveries_idempotency_key'), table_name='email_deliveries')
    op.drop_table('email_deliveries')
    if op.get_context().dialect.name == 'postgresql':
        email_status.drop(op.get_bind(), checkfirst=False)
