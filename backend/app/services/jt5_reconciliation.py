"""
Conservative JT5 stale-attempt reconciliation.

Never republish a task or retry a browser action from this reconciler.
A queued message may have been delivered despite a lost broker acknowledgement.
An in-progress worker may have clicked Submit before crashing.
"""
import json
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import func

from app.models.application import (
    Application,
    ApplicationAutomationState,
    ApplicationStatus,
    SubmissionEvidenceType,
)
from app.models.submission_integrity import SubmissionAttempt, SubmissionAttemptStatus
from app.services.application_state import (
    application_state_transition_manifest,
    normalize_state,
    record_submission_evidence,
    transition_application_state,
)

_RECOVERABLE_STATUSES = (
    SubmissionAttemptStatus.queued.value,
    SubmissionAttemptStatus.in_progress.value,
)


def _utc(timestamp):
    return (
        timestamp.replace(tzinfo=timezone.utc)
        if timestamp.tzinfo is None else timestamp.astimezone(timezone.utc)
    )


def _recovery_candidates(db, cutoff, worker_restarted, limit):
    stale = func.coalesce(
        SubmissionAttempt.started_at,
        SubmissionAttempt.queued_at,
        SubmissionAttempt.created_at,
    ) <= cutoff
    eligible = stale
    if worker_restarted:
        eligible = stale | (
            SubmissionAttempt.status == SubmissionAttemptStatus.in_progress.value
        )
    return (
        db.query(SubmissionAttempt)
        .filter(
            SubmissionAttempt.attempt_metadata["execution_contract"].as_string() == "jt5",
            SubmissionAttempt.status.in_(_RECOVERABLE_STATUSES),
            eligible,
        )
        .order_by(SubmissionAttempt.id)
        .limit(limit)
        .all()
    )


def _active_jt5_attempt(attempt):
    if attempt is None:
        return False
    return (
        attempt.status in _RECOVERABLE_STATUSES
        and (attempt.attempt_metadata or {}).get("execution_contract") == "jt5"
    )


def _reconciliation_reason(attempt, cutoff, worker_restarted):
    if not _active_jt5_attempt(attempt):
        return None
    if worker_restarted and attempt.status == SubmissionAttemptStatus.in_progress.value:
        return "worker_restarted_in_progress"
    timestamp = attempt.started_at or attempt.queued_at or attempt.created_at
    if timestamp is None:
        return None
    if _utc(timestamp) > cutoff:
        return None
    return "stale_" + attempt.status


def _mark_uncertain(db, attempt, now, reason):
    attempt.status = SubmissionAttemptStatus.uncertain.value
    attempt.completed_at = now.replace(tzinfo=None)
    attempt.attempt_metadata = {
        **(attempt.attempt_metadata or {}),
        "dispatch_status": "reconciliation_required",
        "reconciliation_reason": reason,
        "reconciled_at": now.isoformat(),
        "automatic_retry_allowed": False,
    }
    application = (
        db.query(Application)
        .filter(Application.id == attempt.application_id)
        .with_for_update()
        .first()
    )
    if application is None:
        return
    state = normalize_state(application.automation_state)
    if state in ("confirmed", "submitted"):
        return
    target_state = ApplicationAutomationState.submission_uncertain.value
    allowed = application_state_transition_manifest()["allowed_transitions"].get(state, [])
    # Reconcile the attempt without overwriting a review, withdrawal, or other
    # state for which the canonical lifecycle does not allow this transition.
    if state != target_state and target_state not in allowed:
        return
    event = (
        "jt5_worker_restart_requires_reconciliation"
        if reason == "worker_restarted_in_progress"
        else "jt5_stale_attempt_requires_reconciliation"
    )
    transition_application_state(
        db, application, ApplicationAutomationState.submission_uncertain,
        event, {"attempt_reference": attempt.reference},
    )


def reconcile_stale_jt5_attempts(
    db, *, now=None, stale_after_minutes=30, limit=100,
    worker_restarted=False, commit=True,
):
    """
    Reconcile stale attempts or claims whose sole owning worker has stopped.

    Only the OneHost startup path may assert worker_restarted. A fresh queued
    message remains claimable; an interrupted claim is uncertain at any age.
    commit=False lets startup keep all recovery changes in its own transaction.
    """
    if stale_after_minutes < 1:
        raise ValueError("stale_after_minutes must be positive")
    if limit < 1:
        raise ValueError("limit must be positive")
    now = _utc(now or datetime.now(timezone.utc))
    cutoff = now - timedelta(minutes=stale_after_minutes)
    candidates = _recovery_candidates(db, cutoff, worker_restarted, limit)
    reconciled = []
    for candidate in candidates:
        attempt = (
            db.query(SubmissionAttempt)
            .filter(SubmissionAttempt.id == candidate.id)
            .with_for_update()
            .populate_existing()
            .first()
        )
        reason = _reconciliation_reason(attempt, cutoff, worker_restarted)
        if reason is None:
            continue
        _mark_uncertain(db, attempt, now, reason)
        reconciled.append(attempt.reference)
    if commit:
        db.commit()
    else:
        db.flush()
    return reconciled


def _employer_receipt(attempt: SubmissionAttempt) -> Optional[dict]:
    """Fetch the employer-side receipt for an uncertain attempt.

    The receipt transport is mock-only in tests; production wiring supplies the
    employer receipt base URL through attempt metadata. No real network access is
    performed here.
    """

    metadata = attempt.attempt_metadata or {}
    base = str(metadata.get("employer_receipt_base_url") or "").strip()
    reference = str(metadata.get("receipt_reference") or attempt.reference or "").strip()
    if not base or not reference:
        return None
    url = f"{base.rstrip('/')}/receipt/{reference}"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8") or "{}")
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _uncertain_jt5_attempt(db, application_id: int) -> Optional[SubmissionAttempt]:
    return (
        db.query(SubmissionAttempt)
        .filter(
            SubmissionAttempt.application_id == application_id,
            SubmissionAttempt.attempt_metadata["execution_contract"].as_string() == "jt5",
            SubmissionAttempt.status == SubmissionAttemptStatus.uncertain.value,
        )
        .order_by(SubmissionAttempt.id.desc())
        .first()
    )


def reconcile_jt5_receipt(db, application_id: int) -> dict:
    """Reconcile an uncertain JT5 attempt against the employer receipt store.

    A retry is only permitted once the employer receipt has been observed. If the
    receipt is unavailable or insufficient, the attempt stays uncertain and retry
    stays blocked. A sufficient receipt closes the attempt fail-closed.
    """

    attempt = _uncertain_jt5_attempt(db, application_id)
    if attempt is None:
        return {
            "recovered": False,
            "application_id": application_id,
            "reason": "no_uncertain_jt5_attempt",
        }

    receipt = _employer_receipt(attempt)
    if not isinstance(receipt, dict) or receipt.get("is_sufficient") is not True:
        return {
            "recovered": False,
            "application_id": application_id,
            "attempt_reference": attempt.reference,
            "reason": "employer_receipt_unavailable_or_insufficient",
            "automatic_retry_allowed": False,
        }

    application = (
        db.query(Application)
        .filter(Application.id == application_id)
        .with_for_update()
        .first()
    )
    if application is None:
        return {"recovered": False, "application_id": application_id, "reason": "application_not_found"}

    current_state = normalize_state(application.automation_state)
    if current_state in (
        ApplicationAutomationState.submitted.value,
        ApplicationAutomationState.confirmed.value,
    ):
        return {
            "recovered": True,
            "application_id": application_id,
            "attempt_reference": attempt.reference,
            "reason": "already_terminal",
            "state": current_state,
        }

    record_submission_evidence(
        db,
        application,
        SubmissionEvidenceType.confirmation_page,
        is_sufficient=True,
        final_url=str(receipt.get("final_url") or application.application_target_url or ""),
        confirmation_text=str(receipt.get("confirmation_text") or "Application received"),
        external_application_id=str(receipt.get("external_application_id") or ""),
        metadata={
            "attempt_reference": attempt.reference,
            "receipt_id": str(receipt.get("receipt_id") or ""),
            "employer_receipt_base_url": str((attempt.attempt_metadata or {}).get("employer_receipt_base_url") or ""),
            "source": "jt5_receipt_reconciliation",
        },
    )
    application.status = ApplicationStatus.applied
    if application.applied_at is None:
        application.applied_at = datetime.utcnow()
    transition_application_state(
        db,
        application,
        ApplicationAutomationState.submitted,
        "jt5_receipt_reconciled_submitted",
        {"attempt_reference": attempt.reference},
    )
    transition_application_state(
        db,
        application,
        ApplicationAutomationState.confirmed,
        "jt5_receipt_reconciled_confirmed",
        {"attempt_reference": attempt.reference},
    )

    attempt.status = SubmissionAttemptStatus.succeeded.value
    attempt.completed_at = datetime.utcnow()
    return {
        "recovered": True,
        "application_id": application_id,
        "attempt_reference": attempt.reference,
        "reason": "employer_receipt_confirmed",
        "state": ApplicationAutomationState.confirmed.value,
    }
