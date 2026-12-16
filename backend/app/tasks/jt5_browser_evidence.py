"""Normalize browser evidence without inventing submission confirmation."""
from __future__ import annotations

from typing import Any, Dict

_SUBMIT_LOG_ACTIONS = frozenset({
    "ats_submit_clicked", "submit clicked", "submit_clicked", "final_submit",
})
_PRE_BROWSER_ERRORS = frozenset({
    "invalid or unsupported job url",
    "placeholder url; manual application required",
    "placeholder url; automatic application unavailable",
    "playwright not installed",
})


def _log_actions(result: Dict[str, Any]) -> set[str]:
    actions: set[str] = set()
    for key in ("log", "step_log"):
        for item in result.get(key) or []:
            if isinstance(item, dict):
                action = str(item.get("action") or "").strip().lower()
                if action:
                    actions.add(action)
    return actions


def _has_browser_activity(result: Dict[str, Any], actions: set[str]) -> bool:
    """
    Return true only for evidence that the browser actually entered a flow.

    The form filler initializes ``ats_adapter`` to ``generic`` before URL
    validation and Playwright import, so that placeholder is not browser
    activity evidence.
    """
    adapter = str(result.get("ats_adapter") or "").strip().lower()
    runtime_adapter = str(result.get("adapter_name") or "").strip().lower()
    truthy_fields = (
        "submitted_at", "fields_filled_count", "fields_filled", "screenshot",
        "handoff_required", "handoff_snapshot", "step_evidence", "control_evidence",
        "upload_evidence", "validation_errors", "confirmation_evidence", "form_evidence",
        "application_url", "application_entry_method", "final_url", "steps_completed",
    )
    strict_boolean_fields = (
        "submit_clicked", "browser_started", "submission_confirmed",
        "application_form_detected", "ready_to_submit",
    )
    return bool(
        actions
        or result.get("log")
        or result.get("step_log")
        or any(name and name != "generic" for name in (adapter, runtime_adapter))
        or any(result.get(key) is True for key in strict_boolean_fields)
        or any(result.get(key) for key in truthy_fields)
    )


def _normalize_final_action(normalized: Dict[str, Any], final_action: bool, browser_activity: bool) -> None:
    """Prefer positive final-action evidence over stale negative metadata."""
    attempted = normalized.get("final_submit_attempted")
    if attempted is None:
        normalized["final_submit_attempted"] = True if final_action else None if browser_activity else False
    elif attempted is False and final_action:
        normalized["final_submit_attempted"] = True


def normalize_jt5_browser_result(result: Any) -> Dict[str, Any]:
    """
    Map form_filler / ATS flow outputs onto the JT5 evidence contract.

    Never invent confirmation. Only mark pre_submit_failure_verified when the
    failure is provably before any final-submit attempt.
    """
    if not isinstance(result, dict):
        return {
            "success": False,
            "error": "non_dict_browser_result",
            "final_submit_attempted": None,
            "pre_submit_failure_verified": False,
        }
    normalized = dict(result)
    actions = _log_actions(normalized)
    browser_activity = _has_browser_activity(normalized, actions)
    submit_clicked = bool(normalized.get("submit_clicked"))
    submit_from_log = bool(actions & _SUBMIT_LOG_ACTIONS)
    final_action = bool(
        submit_clicked or submit_from_log or normalized.get("submitted_at")
        or normalized.get("submission_confirmed") is True
    )
    _normalize_final_action(normalized, final_action, browser_activity)
    if normalized.get("pre_submit_failure_verified") is True:
        if submit_clicked or submit_from_log or normalized.get("final_submit_attempted") is not False or browser_activity:
            normalized["pre_submit_failure_verified"] = False
        return normalized
    error_text = str(normalized.get("error") or "").strip().lower()
    if (
        normalized.get("success") is False
        and normalized.get("final_submit_attempted") is False
        and not submit_from_log
        and error_text in _PRE_BROWSER_ERRORS
        and not browser_activity
    ):
        normalized["pre_submit_failure_verified"] = True
    else:
        normalized.setdefault("pre_submit_failure_verified", False)
    return normalized


def _classify_browser_result(result: Dict[str, Any]) -> str:
    """
    Fail closed unless durable confirmation or explicit pre-submit proof exists.

    A missing timestamp or an error message alone cannot establish that the
    employer never received the final action.
    """
    normalized = normalize_jt5_browser_result(result)
    if not isinstance(normalized, dict):
        return "submission_uncertain"
    evidence = normalized.get("confirmation_evidence") or []
    if isinstance(evidence, dict):
        evidence = [evidence]
    if normalized.get("success") and any(
        isinstance(item, dict) and bool(item.get("is_sufficient"))
        for item in evidence
    ):
        return "confirmed"
    if (
        normalized.get("success") is False
        and normalized.get("final_submit_attempted") is False
        and normalized.get("pre_submit_failure_verified") is True
    ):
        return "failed_pre_submit"
    return "submission_uncertain"
