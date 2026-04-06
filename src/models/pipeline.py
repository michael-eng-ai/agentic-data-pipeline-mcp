"""SQLAlchemy ORM models for pipeline execution tracking.

These models mirror the pipeline_runs and pipeline_stages tables and are
the single source of truth for pipeline state transitions.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Shared declarative base for all ORM models."""

    pass


class PipelineRun(Base):
    """Represents a single end-to-end pipeline execution."""

    __tablename__ = "pipeline_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="pending")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    config_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # type: ignore[assignment]
    error_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    stages: Mapped[list[PipelineStage]] = relationship(back_populates="run", cascade="all, delete-orphan")

    def mark_running(self) -> None:
        """Transition to running state with timestamp."""
        self.status = "running"
        self.started_at = datetime.now().astimezone()

    def mark_completed(self) -> None:
        """Transition to completed state with timestamp."""
        self.status = "completed"
        self.finished_at = datetime.now().astimezone()

    def mark_failed(self, error: str) -> None:
        """Transition to failed state with error context."""
        self.status = "failed"
        self.finished_at = datetime.now().astimezone()
        self.error_summary = error


class PipelineStage(Base):
    """Tracks an individual stage within a pipeline run."""

    __tablename__ = "pipeline_stages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("pipeline_runs.id"), nullable=False)
    stage_name: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="pending")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # type: ignore[assignment]
    error_detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    record_count: Mapped[int | None] = mapped_column(Integer)

    run: Mapped[PipelineRun] = relationship(back_populates="stages")

    def mark_running(self) -> None:
        self.status = "running"
        self.started_at = datetime.now().astimezone()

    def mark_completed(self, metrics: dict | None = None) -> None:
        self.status = "completed"
        self.finished_at = datetime.now().astimezone()
        if metrics:
            self.metrics = metrics

    def mark_failed(self, error: str) -> None:
        self.status = "failed"
        self.finished_at = datetime.now().astimezone()
        self.error_detail = error
