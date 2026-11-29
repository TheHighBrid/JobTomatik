"""Tests for the additive database migration in ``app.main._safe_migrate``.

These tests verify that backward-compatible schema upgrades run cleanly on a
fresh database (no-op when all columns exist) and restore columns that are
missing from legacy databases.
"""

from sqlalchemy import create_engine, inspect as sa_inspect, text

from app.database import Base
from app.main import _safe_migrate


def _column_names(engine, table):
    inspector = sa_inspect(engine)
    with engine.connect() as conn:
        return {c["name"] for c in inspector.get_columns(table)}


def test_safe_migrate_is_noop_on_fresh_database():
    """On a fresh database (all columns present), _safe_migrate should not raise."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    _safe_migrate(engine)
    _safe_migrate(engine)  # idempotent


def test_safe_migrate_adds_missing_users_automation_settings():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        conn.execute(text("ALTER TABLE users DROP COLUMN automation_settings"))
        conn.commit()
    assert "automation_settings" not in _column_names(engine, "users")
    _safe_migrate(engine)
    assert "automation_settings" in _column_names(engine, "users")


def test_safe_migrate_adds_missing_application_columns_without_indexes():
    """Drop columns that have no dependent indexes, then verify restoration."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        conn.execute(text("ALTER TABLE applications DROP COLUMN source_listing_url"))
        conn.execute(text("ALTER TABLE applications DROP COLUMN submission_attempt_count"))
        conn.commit()
    assert "source_listing_url" not in _column_names(engine, "applications")
    assert "submission_attempt_count" not in _column_names(engine, "applications")
    _safe_migrate(engine)
    assert "source_listing_url" in _column_names(engine, "applications")
    assert "submission_attempt_count" in _column_names(engine, "applications")


def test_safe_migrate_adds_missing_answer_policy_columns_without_indexes():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        conn.execute(text("ALTER TABLE applicant_answer_policies DROP COLUMN encrypted_fallbacks"))
        conn.execute(text("ALTER TABLE applicant_answer_policies DROP COLUMN consent_metadata"))
        conn.commit()
    assert "encrypted_fallbacks" not in _column_names(engine, "applicant_answer_policies")
    assert "consent_metadata" not in _column_names(engine, "applicant_answer_policies")
    _safe_migrate(engine)
    assert "encrypted_fallbacks" in _column_names(engine, "applicant_answer_policies")
    assert "consent_metadata" in _column_names(engine, "applicant_answer_policies")


def test_safe_migrate_adds_missing_followup_columns_without_indexes():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        conn.execute(text("ALTER TABLE followups DROP COLUMN approved_at"))
        conn.execute(text("ALTER TABLE followups DROP COLUMN updated_at"))
        conn.commit()
    assert "approved_at" not in _column_names(engine, "followups")
    assert "updated_at" not in _column_names(engine, "followups")
    _safe_migrate(engine)
    assert "approved_at" in _column_names(engine, "followups")
    assert "updated_at" in _column_names(engine, "followups")
