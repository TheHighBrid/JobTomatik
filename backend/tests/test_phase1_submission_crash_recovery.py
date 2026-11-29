"""Phase 1: crash after mock portal accept, restart, reconcile receipt, exactly one submission."""

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.models.application import Application, ApplicationAutomationState, ApplicationStatus
from app.models.submission_integrity import SubmissionAttempt, SubmissionAttemptStatus
from app.services import jt5_reconciliation
from app.services.application_attempt_jt5 import reserve_jt5_attempt
from app.services.application_execution_gate import ApplyDecision
from app.services.jt5_reconciliation import reconcile_jt5_receipt, reconcile_stale_jt5_attempts
from app.tasks.jt5_execution import execute_reserved_application
from tests.conftest import TestingSessionLocal
from tests.test_jt5_reservation_and_worker import _application, _job, _user


class _MockAshbyPortalHandler(BaseHTTPRequestHandler):
    def _json(self, code: int, obj: dict) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if not path.startswith("/receipt/"):
            self.send_response(404)
            self.end_headers()
            return
        reference = path[len("/receipt/"):]
        receipt = self.server.state["receipts"].get(reference)
        if receipt is None:
            self.send_response(404)
            self.end_headers()
            return
        self._json(200, receipt)

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) or b"{}"
        payload = json.loads(raw.decode("utf-8") or "{}")
        with self.server.state_lock:
            self.server.state["submissions"] += 1
            count = self.server.state["submissions"]
            receipt = {
                "receipt_id": f"rcpt-{count}",
                "attempt_reference": str(payload.get("attempt_reference") or f"attempt-{count}"),
                "confirmation_text": "Application received",
                "is_sufficient": True,
                "external_application_id": f"employer-{count}",
                "final_url": f"{self.server.origin}/submissions/{count}",
            }
            self.server.state["receipts"][receipt["attempt_reference"]] = receipt
        self._json(200, receipt)

    def log_message(self, *args) -> None:
        pass


class MockAshbyPortal:
    def __init__(self):
        self.state = {"submissions": 0, "receipts": {}}
        self.state_lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockAshbyPortalHandler)
        self.server.state = self.state
        self.server.state_lock = self.state_lock
        self.server.origin = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.origin = self.server.origin
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def submit(self, payload: dict) -> dict:
        with self.state_lock:
            self.state["submissions"] += 1
            count = self.state["submissions"]
            receipt = {
                "receipt_id": f"rcpt-{count}",
                "attempt_reference": str(payload.get("attempt_reference") or f"attempt-{count}"),
                "confirmation_text": "Application received",
                "is_sufficient": True,
                "external_application_id": f"employer-{count}",
                "final_url": f"{self.origin}/submissions/{count}",
            }
            self.state["receipts"][receipt["attempt_reference"]] = receipt
        return receipt

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _start_mock_portal() -> MockAshbyPortal:
    return MockAshbyPortal()


@pytest.fixture(autouse=True)
def enable_live_submission_for_synthetic_jt5_tests(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "allow_real_application_submit", True)


def test_crash_after_mock_accept_restarts_reconciles_and_confirms_exactly_one(db_session, monkeypatch):
    portal = _start_mock_portal()
    try:
        owner = _user(db_session, email="phase1-crash-owner@example.com")
        job = _job(db_session)
        application = _application(db_session, owner, job)
        db_session.commit()
        _, attempt = reserve_jt5_attempt(
            db_session,
            application_id=application.id,
            authenticated_user_id=owner.id,
        )
        db_session.commit()
        reference = attempt.reference
        attempt.attempt_metadata = {
            **(attempt.attempt_metadata or {}),
            "employer_receipt_base_url": portal.origin,
            "receipt_reference": reference,
        }
        db_session.commit()

        async def crashing_fill(*args, **kwargs):
            request = urllib.request.Request(
                f"{portal.origin}/submit",
                data=json.dumps({"attempt_reference": reference}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                response.read()
            raise SystemExit("synthetic crash after mock portal accepted submission")

        monkeypatch.setattr("app.tasks.jt5_execution.fill_and_submit_application", crashing_fill)

        with pytest.raises(SystemExit):
            execute_reserved_application.run(application.id, reference)

        assert portal.state["submissions"] == 1
        db_session.expire_all()
        crashed_attempt = db_session.query(SubmissionAttempt).filter_by(reference=reference).one()
        crashed_application = db_session.get(Application, application.id)
        assert crashed_attempt.status == SubmissionAttemptStatus.in_progress.value
        assert crashed_application.automation_state == ApplicationAutomationState.applying.value

        reconciled = reconcile_stale_jt5_attempts(db_session, worker_restarted=True, commit=True)
        assert reference in reconciled

        db_session.expire_all()
        application = db_session.get(Application, application.id)
        assert application.automation_state == ApplicationAutomationState.submission_uncertain.value

        receipt_result = reconcile_jt5_receipt(db_session, application.id)
        assert receipt_result.get("recovered") is True

        db_session.commit()
        db_session.expire_all()
        application = db_session.get(Application, application.id)
        saved_attempt = db_session.query(SubmissionAttempt).filter_by(reference=reference).one()
        assert application.automation_state == ApplicationAutomationState.confirmed.value
        assert application.status == ApplicationStatus.applied
        assert saved_attempt.status == SubmissionAttemptStatus.succeeded.value
        assert portal.state["submissions"] == 1

        decision, next_attempt = reserve_jt5_attempt(
            db_session,
            application_id=application.id,
            authenticated_user_id=owner.id,
        )
        assert decision.decision is ApplyDecision.ALREADY_CONFIRMED
        assert next_attempt is None
    finally:
        portal.server.shutdown()
        portal.server.server_close()
