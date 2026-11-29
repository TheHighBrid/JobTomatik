"""Application outcome tracking model.

Tracks application outcomes independently: acknowledgement, screening, interview, rejection, withdrawal, or pending.
Includes source, adapter and schema version, stage, normalized error code, retryability, attempt count,
and redacted receipt metadata.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, JSON, String
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class ApplicationOutcome(Base):
    """Track application outcomes from portals and adapters."""
    
    __tablename__ = "application_outcomes"
    __table_args__ = (
        Index("ix_application_outcomes_application_id", "application_id"),
        Index("ix_application_outcomes_user_id", "user_id"),
        Index("ix_application_outcomes_stage", "stage"),
        Index("ix_application_outcomes_observed_at", "observed_at"),
        Index("ix_application_outcomes_normalized_error_code", "normalized_error_code"),
        Index("ix_application_outcomes_source", "source"),
        Index("ix_application_outcomes_adapter", "adapter"),
    )

    id = Column(Integer, primary_key=True, index=True)
    application_id = Column(Integer, ForeignKey("applications.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    source = Column(String(50), nullable=False)  # portal, adapter, etc.
    adapter = Column(String(50), nullable=True)
    schema_version = Column(String(20), nullable=True)
    stage = Column(String(50), nullable=False)  # acknowledgement, screening, interview, rejection, withdrawal, pending
    normalized_error_code = Column(String(100), nullable=True)
    retryable = Column(Integer, nullable=False, default=0)  # Using Integer for SQLite compatibility
    attempt_count = Column(Integer, nullable=False, default=0)
    receipt_metadata_redacted = Column(JSON, nullable=True)
    outcome_metadata = Column(JSON, nullable=True)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    application = relationship("Application", back_populates="outcomes")
    user = relationship("User", back_populates="application_outcomes")

    def to_dict(self) -> Dict[str, Any]:
        """Serialize outcome to dictionary."""
        return {
            "id": self.id,
            "application_id": self.application_id,
            "user_id": self.user_id,
            "source": self.source,
            "adapter": self.adapter,
            "schema_version": self.schema_version,
            "stage": self.stage,
            "normalized_error_code": self.normalized_error_code,
            "retryable": bool(self.retryable),
            "attempt_count": self.attempt_count,
            "receipt_metadata_redacted": self.receipt_metadata_redacted,
            "outcome_metadata": self.outcome_metadata,
            "observed_at": self.observed_at.isoformat() if self.observed_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }

    @classmethod
    def create_outcome(
        cls,
        application_id: int,
        user_id: int,
        source: str,
        stage: str,
        *,
        adapter: Optional[str] = None,
        schema_version: Optional[str] = None,
        normalized_error_code: Optional[str] = None,
        retryable: bool = False,
        attempt_count: int = 0,
        receipt_metadata_redacted: Optional[Dict[str, Any]] = None,
        outcome_metadata: Optional[Dict[str, Any]] = None,
        observed_at: Optional[datetime] = None,
    ) -> "ApplicationOutcome":
        """Create a new outcome record."""
        return cls(
            application_id=application_id,
            user_id=user_id,
            source=source,
            adapter=adapter,
            schema_version=schema_version,
            stage=stage,
            normalized_error_code=normalized_error_code,
            retryable=1 if retryable else 0,
            attempt_count=attempt_count,
            receipt_metadata_redacted=receipt_metadata_redacted,
            outcome_metadata=outcome_metadata,
            observed_at=observed_at or datetime.utcnow(),
        )


# Valid outcome stages
VALID_STAGES = {
    "acknowledgement",
    "screening",
    "interview",
    "rejection",
    "withdrawal",
    "pending",
    "offer",
    "accepted",
}

# Valid sources
VALID_SOURCES = {
    "portal",
    "adapter",
    "email",
    "manual",
    "webhook",
    "api",
}