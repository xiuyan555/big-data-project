from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker

from app import config as app_config
from app.db import utc
from app.models import AuditLog, CalendarEntry, Competition, OutboxEvent, ReminderJob, Subscription, User
from app.routers.admin import change_calendar_entry, change_deadline
from app.routers.competitions import get_competition, list_competitions
from app.schemas import CompetitionOutput, DeadlineUpdate
from app.seed import seed_demo


def test_public_calendar_supports_each_precision_and_empty_legacy_entries(session_factory):
    with session_factory() as db:
        competitions = list_competitions(q="", category="", include_expired=False, db=db)
        by_key = {item.external_key: CompetitionOutput.model_validate(item) for item in competitions}
        primary = by_key["data-lab"]
        school, schedule = primary.calendar_entries
        assert (school.kind, school.deadline_precision, school.deadline_at) == ("school_selection", "date", None)
        assert school.deadline_date and school.evidence["origin"] == "bundled_fixture"
        assert school.scope == "演示大学" and school.source_url == primary.source_url
        assert (schedule.kind, schedule.deadline_precision, schedule.deadline_date) == (
            "competition_schedule", "datetime", None,
        )
        assert schedule.deadline_at > primary.deadline_at
        assert primary.deadline_at and primary.deadline_precision == "datetime"
        assert by_key["design-future"].calendar_entries[0].deadline_precision == "datetime"
        assert by_key["math-explore"].calendar_entries == []
        assert CompetitionOutput.model_validate(get_competition(primary.id, db)) == primary


def test_admin_calendar_changes_are_audited_and_seed_preserves_them(session_factory):
    local_time = datetime.fromisoformat("2027-06-01T18:00:00+08:00")
    payload = DeadlineUpdate(precision="datetime", deadline_at=local_time, reason="校内选拔时间调整演练")
    with session_factory() as db:
        competition = db.scalar(select(Competition).where(Competition.external_key == "data-lab"))
        admin = db.scalar(select(User).where(User.role == "admin"))
        school, schedule = competition.calendar_entries
        ids = (competition.id, school.id)
        old_date = school.deadline_date
        organizer_deadline = utc(competition.deadline_at)
        schedule_deadline = utc(schedule.deadline_at)
        updated = CompetitionOutput.model_validate(change_calendar_entry(*ids, payload, user=admin, db=db))
        assert updated.version == 2
        assert updated.deadline_at == organizer_deadline
        assert updated.calendar_entries[1].deadline_at == schedule_deadline
        assert updated.calendar_entries[0].previous_deadline_precision == "date"
        assert updated.calendar_entries[0].previous_deadline_date == old_date
        assert updated.calendar_entries[0].evidence["origin"] == "demo_admin_edit"

    assert seed_demo(session_factory)["imported_or_updated"] == 0
    with session_factory() as db:
        competition_id, entry_id = ids
        school = db.get(CalendarEntry, entry_id)
        assert utc(school.deadline_at) == utc(local_time)
        assert school.previous_deadline_date == old_date
        audit = db.scalar(select(AuditLog).where(AuditLog.action == "demo_calendar_entry_changed"))
        assert (audit.object_id, audit.detail["competition_id"]) == (entry_id, competition_id)
        assert audit.detail["before"]["deadline_date"] == old_date
        assert audit.detail["after"]["deadline_at"] == utc(local_time).isoformat()
        assert audit.detail["reason"] == payload.reason


def test_admin_organizer_update_keeps_existing_shape_and_adds_previous_deadline(session_factory):
    with session_factory() as db:
        competition = db.scalar(select(Competition).where(Competition.external_key == "data-lab"))
        admin = db.scalar(select(User).where(User.role == "admin"))
        original = utc(competition.deadline_at).isoformat()
        payload = DeadlineUpdate(precision="unknown", reason="暂未公布新截止时间")
        updated = CompetitionOutput.model_validate(change_deadline(competition.id, payload, user=admin, db=db))
        assert updated.deadline_at is None
        assert updated.deadline_precision == "unknown"
        evidence = updated.evidence["deadline"]
        assert evidence["previous"] == {
            "deadline_precision": "datetime", "deadline_at": original, "deadline_date": None,
        }
        assert evidence["value"] == payload.model_dump(mode="json")
        assert evidence["origin"] == "demo_admin_edit"
        assert payload.reason in evidence["quote"]
        assert len(updated.calendar_entries) == 2


def test_admin_calendar_enforces_entry_scope_and_demo_gate(session_factory):
    with session_factory() as db:
        first = db.scalar(select(Competition).where(Competition.external_key == "data-lab"))
        other = db.scalar(select(Competition).where(Competition.external_key == "design-future"))
        admin = db.scalar(select(User).where(User.role == "admin"))
        payload = DeadlineUpdate(precision="unknown", reason="测试修改范围限制")
        with pytest.raises(HTTPException) as error:
            change_calendar_entry(other.id, first.calendar_entries[0].id, payload, user=admin, db=db)
        assert error.value.status_code == 404
        first.is_demo = False
        with pytest.raises(HTTPException) as error:
            change_calendar_entry(first.id, first.calendar_entries[0].id, payload, user=admin, db=db)
        assert error.value.status_code == 400


def test_calendar_migration_round_trip_preserves_existing_subscriptions(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'campuscomp.db').as_posix()}"
    monkeypatch.setattr(app_config, "settings", replace(app_config.settings, database_url=url))
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    command.upgrade(config, "head")
    engine = create_engine(url)
    try:
        factory = sessionmaker(engine, expire_on_commit=False)
        seed_demo(factory)
        with factory.begin() as db:
            competition = db.scalar(select(Competition).where(Competition.external_key == "data-lab"))
            other = db.scalar(select(Competition).where(Competition.external_key == "design-future"))
            user = db.scalar(select(User).where(User.role == "student"))
            subscription = Subscription(user_id=user.id, competition_id=competition.id,
                                        milestone_id=competition.calendar_entries[1].id, version=3)
            unaffected = Subscription(user_id=user.id, competition_id=other.id, version=7)
            db.add_all([subscription, unaffected])
            db.flush()
            due_at = utc(competition.deadline_at) - timedelta(hours=24)
            jobs = [
                ReminderJob(subscription_id=subscription.id, competition_version=1, subscription_version=3,
                            due_at=due_at, dedup_key=f"calendar-{state}", state=state)
                for state in ("pending", "queued", "sent")
            ]
            db.add_all([*jobs, ReminderJob(
                subscription_id=unaffected.id, competition_version=1, subscription_version=7,
                due_at=due_at, dedup_key="organizer-pending", state="pending",
            )])
            db.flush()
            db.add(OutboxEvent(reminder_id=jobs[1].id, state="queued"))
            subscription_id, unaffected_id = subscription.id, unaffected.id
            queued_job_id = jobs[1].id

        command.downgrade(config, "710999d8b353")
        assert "calendar_entries" not in inspect(engine).get_table_names()
        command.upgrade(config, "head")
        foreign_keys = inspect(engine).get_foreign_keys("subscriptions")
        assert any(key["referred_table"] == "calendar_entries" and key["constrained_columns"] == ["milestone_id"]
                   for key in foreign_keys)
        with factory() as db:
            reverted = db.get(Subscription, subscription_id)
            assert (reverted.milestone_id, reverted.version) == (None, 4)
            assert db.get(Subscription, unaffected_id).version == 7
            assert dict(db.execute(select(ReminderJob.dedup_key, ReminderJob.state)).all()) == {
                "calendar-pending": "cancelled", "calendar-queued": "cancelled",
                "calendar-sent": "sent", "organizer-pending": "pending",
            }
            assert db.scalar(select(OutboxEvent.reminder_id)) == queued_job_id
            assert db.scalar(select(CalendarEntry.id)) is None
        assert seed_demo(factory)["imported_or_updated"] == 0
        with factory() as db:
            assert db.get(Subscription, subscription_id).milestone_id is None
            assert len(db.scalars(select(CalendarEntry)).all()) == 3
    finally:
        engine.dispose()
