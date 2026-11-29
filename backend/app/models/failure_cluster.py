"""Failure cluster model for grouping execution failures by portal, schema, stage, and error code."""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Dict, List, Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, JSON, String
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class FailureCluster(Base):
    """Cluster of execution failures by portal, schema fingerprint, stage, and error code."""
    
    __tablename__ = "failure_clusters"
    __table_args__ = (
        Index("ix_failure_clusters_user_id", "user_id"),
        Index("ix_failure_clusters_portal", "portal"),
        Index("ix_failure_clusters_schema_fingerprint", "schema_fingerprint"),
        Index("ix_failure_clusters_stage", "stage"),
        Index("ix_failure_clusters_error_code", "error_code"),
        Index("ix_failure_clusters_last_seen", "last_seen"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    portal = Column(String(50), nullable=False)
    schema_fingerprint = Column(String(64), nullable=False)
    stage = Column(String(50), nullable=False)
    error_code = Column(String(100), nullable=False)
    count = Column(Integer, nullable=False, default=1)
    first_seen = Column(DateTime(timezone=True), nullable=False)
    last_seen = Column(DateTime(timezone=True), nullable=False)
    sample_application_ids = Column(JSON, nullable=True)
    cluster_metadata = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    user = relationship("User", back_populates="failure_clusters")

    def to_dict(self) -> Dict[str, Any]:
        """Serialize cluster to dictionary."""
        return {
            "id": self.id,
            "user_id": self.user_id,
            "portal": self.portal,
            "schema_fingerprint": self.schema_fingerprint,
            "stage": self.stage,
            "error_code": self.error_code,
            "count": self.count,
            "first_seen": self.first_seen.isoformat() if self.first_seen else None,
            "last_seen": self.last_seen.isoformat() if self.last_seen else None,
            "sample_application_ids": self.sample_application_ids or [],
            "cluster_metadata": self.cluster_metadata or {},
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    @classmethod
    def create_or_update(
        cls,
        user_id: int,
        portal: str,
        schema_fingerprint: str,
        stage: str,
        error_code: str,
        application_id: int,
        *,
        cluster_metadata: Optional[Dict[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> "FailureCluster":
        """Create a new cluster or update existing one."""
        now = now or datetime.utcnow()
        return cls(
            user_id=user_id,
            portal=portal,
            schema_fingerprint=schema_fingerprint,
            stage=stage,
            error_code=error_code,
            count=1,
            first_seen=now,
            last_seen=now,
            sample_application_ids=[application_id],
            cluster_metadata=cluster_metadata or {},
        )


class CircuitBreakerState(str, Enum):
    """Circuit breaker states."""
    closed = "closed"
    open = "open"
    half_open = "half_open"


class CircuitBreaker(Base):
    """Per-adapter circuit breaker state persistence."""
    
    __tablename__ = "circuit_breaker_states"
    __table_args__ = (
        Index("ix_circuit_breaker_states_user_adapter", "user_id", "adapter", unique=True),
        Index("ix_circuit_breaker_states_user_id", "user_id"),
        Index("ix_circuit_breaker_states_adapter", "adapter"),
        Index("ix_circuit_breaker_states_state", "state"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    adapter = Column(String(50), nullable=False)
    state = Column(String(20), nullable=False, default=CircuitBreakerState.closed.value)
    failure_count = Column(Integer, nullable=False, default=0)
    success_count = Column(Integer, nullable=False, default=0)
    last_failure_at = Column(DateTime(timezone=True), nullable=True)
    last_success_at = Column(DateTime(timezone=True), nullable=True)
    opened_at = Column(DateTime(timezone=True), nullable=True)
    next_attempt_at = Column(DateTime(timezone=True), nullable=True)
    failure_threshold = Column(Integer, nullable=False, default=5)
    recovery_timeout = Column(Integer, nullable=False, default=300)  # seconds
    half_open_max_calls = Column(Integer, nullable=False, default=3)
    half_open_calls = Column(Integer, nullable=False, default=0)
    state_metadata = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    user = relationship("User", back_populates="circuit_breakers")

    def to_dict(self) -> Dict[str, Any]:
        """Serialize circuit breaker to dictionary."""
        return {
            "id": self.id,
            "user_id": self.user_id,
            "adapter": self.adapter,
            "state": self.state,
            "failure_count": self.failure_count,
            "success_count": self.success_count,
            "last_failure_at": self.last_failure_at.isoformat() if self.last_failure_at else None,
            "last_success_at": self.last_success_at.isoformat() if self.last_success_at else None,
            "opened_at": self.opened_at.isoformat() if self.opened_at else None,
            "next_attempt_at": self.next_attempt_at.isoformat() if self.next_attempt_at else None,
            "failure_threshold": self.failure_threshold,
            "recovery_timeout": self.recovery_timeout,
            "half_open_max_calls": self.half_open_max_calls,
            "half_open_calls": self.half_open_calls,
            "state_metadata": self.state_metadata or {},
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    def is_open(self) -> bool:
        """Check if circuit is open (blocking requests)."""
        return self.state == CircuitBreakerState.open.value

    def can_attempt(self, now: Optional[datetime] = None) -> bool:
        """Check if a request can be attempted."""
        now = now or datetime.utcnow()
        if self.state == CircuitBreakerState.closed.value:
            return True
        if self.state == CircuitBreakerState.open.value:
            if self.next_attempt_at and now >= self.next_attempt_at:
                return True
            return False
        if self.state == CircuitBreakerState.half_open.value:
            return self.half_open_calls < self.half_open_max_calls
        return False

    def record_success(self, now: Optional[datetime] = None) -> None:
        """Record a successful call."""
        now = now or datetime.utcnow()
        self.success_count += 1
        self.last_success_at = now
        if self.state == CircuitBreakerState.half_open.value:
            self.half_open_calls += 1
            if self.half_open_calls >= self.half_open_max_calls:
                self.state = CircuitBreakerState.closed.value
                self.failure_count = 0
                self.half_open_calls = 0
        elif self.state == CircuitBreakerState.closed.value:
            self.failure_count = 0

    def record_failure(self, now: Optional[datetime] = None) -> None:
        """Record a failed call."""
        now = now or datetime.utcnow()
        self.failure_count += 1
        self.last_failure_at = now
        if self.state == CircuitBreakerState.half_open.value:
            self.state = CircuitBreakerState.open.value
            self.opened_at = now
            self.next_attempt_at = now + timedelta(seconds=self.recovery_timeout)
        elif self.state == CircuitBreakerState.closed.value:
            if self.failure_count >= self.failure_threshold:
                self.state = CircuitBreakerState.open.value
                self.opened_at = now
                self.next_attempt_at = now + timedelta(seconds=self.recovery_timeout)