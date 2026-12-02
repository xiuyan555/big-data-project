from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.db import utc, utcnow
from app.models import Competition, Notification, OutboxEvent, ReminderJob, Subscription, User
from app.routers.admin import change_calendar_entry
from app.routers.me import subscribe, subscriptions
from app.schemas import DeadlineUpdate, SubscriptionInput
from app.services.reminders import deliver_event, materialize_due


def _competition(db, key):
    return db.scalar(select(Competition).where(Competition.external_key == key))


def _student(db):
    return db.scalar(select(User).where(User.role == "student"))


def _subscribe(db, competition, milestone_id=None):
    return subscribe(SubscriptionInput(competition_id=competition.id, milestone_id=milestone_id), _student(db), db)


@pytest.mark.parametrize("precision", ["date", "unknown"])
def test_imprecise_school_deadline_keeps_subscription_without_job(session_factory, precision):
    with session_factory() as db:
        competition = _competition(db, "data-lab")
        school = competition.calendar_entries[0]
        school.deadline_precision = precision
        if precision == "unknown":
            school.deadline_date = None

        result = _subscribe(db, competition, school.id)

        [saved] = subscriptions(_student(db), db)
        assert saved["id"] == result["id"]
        assert saved["milestone_id"] == result["milestone_id"] == school.id
        assert result["reminder_scheduled"] is False
        assert db.scalar(select(ReminderJob.id)) is None


def test_subscription_rejects_unrelated_schedule_and_expired_nodes(session_factory):
    with session_factory() as db:
        competition = _competition(db, "data-lab")
        school, schedule = competition.calendar_entries
        unrelated = _competition(db, "design-future").calendar_entries[0]

        for invalid_id in (schedule.id, unrelated.id, 100000):
            with pytest.raises(HTTPException) as error:
                _subscribe(db, competition, invalid_id)
            assert error.value.status_code == 400
            assert error.value.detail == "所选日历节点不可订阅"

        yesterday = utcnow().astimezone(ZoneInfo("Asia/Shanghai")).date() - timedelta(days=1)
        school.deadline_date = yesterday.isoformat()
        with pytest.raises(HTTPException) as error:
            _subscribe(db, competition, school.id)
        assert error.value.status_code == 400
        assert error.value.detail == "所选校内选拔已截止"
        assert db.scalar(select(Subscription.id)) is None


def test_retarget_reuses_subscription_and_cancels_old_queued_job(session_factory):
    with session_factory() as db:
        competition = _competition(db, "design-future")
        school = competition.calendar_entries[0]
        organizer = _subscribe(db, competition)
        old_job = db.scalar(select(ReminderJob))
        old_due = utc(old_job.due_at)
        materialize_due(db, old_due)
        old_event_id = db.scalar(select(OutboxEvent.id))

        school_result = _subscribe(db, competition, school.id)
        assert _subscribe(db, competition, school.id) == school_result
        assert organizer["id"] == school_result["id"]
        assert organizer["milestone_id"] is None
        assert school_result["milestone_id"] == school.id
        assert school_result["reminder_scheduled"] is True
        assert deliver_event(db, old_event_id, old_due) == "cancelled"
        original, school_job = db.scalars(select(ReminderJob).order_by(ReminderJob.id)).all()
        assert original.state == "cancelled"
        assert school_job.subscription_version == 2
        assert utc(school_job.due_at) == utc(school.deadline_at) - timedelta(hours=24)

        organizer_again = _subscribe(db, competition)
        assert organizer_again["id"] == organizer["id"]
        assert organizer_again["milestone_id"] is None
        assert school_job.state == "cancelled"
        resumed = db.scalar(select(ReminderJob).where(ReminderJob.state == "pending"))
        assert resumed.subscription_version == 3
        assert utc(resumed.due_at) == old_due


def test_school_deadline_update_replans_and_delivers_selected_deadline(session_factory):
    with session_factory() as db:
        competition = _competition(db, "design-future")
        school = competition.calendar_entries[0]
        admin = db.scalar(select(User).where(User.role == "admin"))
        _subscribe(db, competition, school.id)
        old_job = db.scalar(select(ReminderJob))
        old_due = utc(old_job.due_at)
        materialize_due(db, old_due)
        old_event_id = db.scalar(select(OutboxEvent.id))
        organizer_deadline = utc(competition.deadline_at)
        new_deadline = utc(school.deadline_at) + timedelta(days=2)

        change_calendar_entry(competition.id, school.id, DeadlineUpdate(
            precision="datetime", deadline_at=new_deadline, reason="校内选拔延期演练",
        ), admin, db)

        assert utc(competition.deadline_at) == organizer_deadline
        assert deliver_event(db, old_event_id, old_due) == "cancelled"
        new_job = db.scalar(select(ReminderJob).where(ReminderJob.state == "pending"))
        new_due = new_deadline - timedelta(hours=24)
        assert new_job.competition_version == competition.version
        assert utc(new_job.due_at) == new_due
        materialize_due(db, new_due)
        new_event_id = db.scalar(select(OutboxEvent.id).where(OutboxEvent.reminder_id == new_job.id))
        assert deliver_event(db, new_event_id, new_due) == "recorded"

        note = db.scalar(select(Notification).where(Notification.kind == "deadline"))
        assert "校内选拔" in note.title
        assert school.label in note.body
        assert new_deadline.isoformat() in note.body
        assert organizer_deadline.isoformat() not in note.body
