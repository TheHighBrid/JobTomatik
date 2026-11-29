"""Phase 1: dry runs must not consume live attempts or re-claim closed submissions."""

from app.models.application import Application, ApplicationAutomationState, ApplicationStatus
from app.models.submission_integrity import SubmissionAttempt
from app.tasks.applications import submit_application_task

from tests.test_jt5_reservation_and_worker import _application, _job, _user


def test_dry_run_on_confirmed_submission_is_idempotent_and_mutation_free(db_session):
    user = _user(db_session, email="phase1-dry-run-confirmed@example.com")
    application = _application(db_session, user, _job(db_session))
    application.automation_state = ApplicationAutomationState.confirmed.value
    application.status = ApplicationStatus.applied
    application.submission_attempt_count = 2
    db_session.commit()

    result = submit_application_task.run(application.id, dry_run=True)

    assert result.get("success") is True
    assert result.get("idempotent") is True

    db_session.expire_all()
    saved = db_session.get(Application, application.id)
    assert saved.automation_state == ApplicationAutomationState.confirmed.value
    assert saved.status == ApplicationStatus.applied
    assert saved.submission_attempt_count == 2


def test_dry_run_does_not_consume_live_attempt_or_claim_submission(db_session, monkeypatch):
    user = _user(db_session, email="phase1-dry-run-ready@example.com")
    job = _job(db_session)
    application = _application(db_session, user, job)
    assert application.submission_attempt_count == 0
    db_session.commit()

    monkeypatch.setattr(
        "app.tasks.applications._ensure_application_method",
        lambda _job: {
            "application_method": "external_url",
            "selected_apply_url": _job.url,
        },
    )

    async def fake_fill(*args, **kwargs):
        return {
            "success": True,
            "dry_run": True,
            "url": args[0] if args else "https://boards.greenhouse.io/example/jobs/1/apply",
            "log": [{"action": "dry_run_submit_skipped"}],
            "submitted_at": None,
            "error": None,
            "fields_filled": 1,
            "requires_manual_review": False,
            "confirmation_evidence": [],
        }

    monkeypatch.setattr("app.tasks.applications.fill_and_submit_application", fake_fill)

    result = submit_application_task.run(application.id, dry_run=True)
    assert result.get("success") is True
    assert result.get("requires_manual_review") is False

    db_session.expire_all()
    saved = db_session.get(Application, application.id)
    assert saved.status == ApplicationStatus.pending
    assert saved.submission_attempt_count == 0
    assert db_session.query(SubmissionAttempt).filter(
        SubmissionAttempt.application_id == application.id
    ).count() == 0
