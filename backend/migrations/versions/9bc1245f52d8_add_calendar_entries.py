"""add competition calendar entries and optional subscription milestone

Revision ID: 9bc1245f52d8
Revises: 710999d8b353
"""
from alembic import op
import sqlalchemy as sa


revision = "9bc1245f52d8"
down_revision = "710999d8b353"
branch_labels = None
depends_on = None

MILESTONE_FK = "fk_subscriptions_milestone_id_calendar_entries"


def upgrade():
    context = op.get_context()
    is_sqlite = context.dialect.name == "sqlite"
    # SQLite may leave successful DDL in place after an interrupted upgrade.
    inspector = sa.inspect(op.get_bind()) if is_sqlite and not context.as_sql else None

    if inspector is None or not inspector.has_table("calendar_entries"):
        op.create_table(
            "calendar_entries",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("competition_id", sa.Integer(), sa.ForeignKey("competitions.id"), nullable=False),
            sa.Column("kind", sa.String(length=30), nullable=False),
            sa.Column("label", sa.String(length=120), nullable=False),
            sa.Column("scope", sa.String(length=120), nullable=False),
            sa.Column("deadline_precision", sa.String(length=20), nullable=False),
            sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("deadline_date", sa.String(length=10), nullable=True),
            sa.Column("source_url", sa.String(length=600), nullable=False),
            sa.Column("evidence", sa.JSON(), nullable=False),
            sa.Column("previous_deadline_precision", sa.String(length=20), nullable=True),
            sa.Column("previous_deadline_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("previous_deadline_date", sa.String(length=10), nullable=True),
            sa.UniqueConstraint("competition_id", "kind", name="uq_calendar_competition_kind"),
        )

    if inspector is not None and any(column["name"] == "milestone_id"
                                     for column in inspector.get_columns("subscriptions")):
        return
    if is_sqlite:
        # An inline nullable reference avoids rebuilding subscriptions and its dependent reminder jobs.
        op.execute(sa.text(
            f"ALTER TABLE subscriptions ADD COLUMN milestone_id INTEGER "
            f"CONSTRAINT {MILESTONE_FK} REFERENCES calendar_entries(id)"
        ))
    else:
        op.add_column("subscriptions", sa.Column(
            "milestone_id", sa.Integer(),
            sa.ForeignKey("calendar_entries.id", name=MILESTONE_FK), nullable=True,
        ))


def downgrade():
    subscriptions = sa.table(
        "subscriptions", sa.column("id", sa.Integer()), sa.column("milestone_id", sa.Integer()),
        sa.column("version", sa.Integer()),
    )
    reminder_jobs = sa.table(
        "reminder_jobs", sa.column("subscription_id", sa.Integer()), sa.column("state", sa.String()),
    )
    selected_milestone = subscriptions.c.milestone_id.is_not(None)
    # The older worker must not process a milestone reminder as an organizer reminder.
    op.execute(reminder_jobs.update().where(
        reminder_jobs.c.subscription_id.in_(sa.select(subscriptions.c.id).where(selected_milestone)),
        reminder_jobs.c.state.in_([op.inline_literal("pending"), op.inline_literal("queued")]),
    ).values(state=op.inline_literal("cancelled")))
    op.execute(subscriptions.update().where(selected_milestone).values(
        version=subscriptions.c.version + op.inline_literal(1),
    ))
    op.drop_column("subscriptions", "milestone_id")
    op.drop_table("calendar_entries")
