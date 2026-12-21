"""SQLAlchemy ORM definitions for ModelScope (SQLite & PostgreSQL compatible)."""

from __future__ import annotations

from datetime import date, datetime

from backend.database import HAS_SQLALCHEMY, Base

if HAS_SQLALCHEMY:
    from sqlalchemy import (
        JSON,
        Boolean,
        Date,
        DateTime,
        Float,
        ForeignKey,
        Integer,
        String,
        Text,
        UniqueConstraint,
        func,
    )
    from sqlalchemy.orm import Mapped, mapped_column

    class Developer(Base):
        __tablename__ = "developers"
        id: Mapped[str] = mapped_column(String(64), primary_key=True)
        slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
        name: Mapped[str] = mapped_column(String(150), nullable=False)
        website_url: Mapped[str | None] = mapped_column(Text, nullable=True)
        is_open_source_focused: Mapped[bool] = mapped_column(Boolean, default=False)

    class DataSource(Base):
        __tablename__ = "data_sources"
        slug: Mapped[str] = mapped_column(String(80), primary_key=True)
        name: Mapped[str] = mapped_column(String(150), nullable=False)
        source_type: Mapped[str] = mapped_column(String(40), nullable=False)
        base_url: Mapped[str] = mapped_column(Text, nullable=False)
        status: Mapped[str] = mapped_column(String(30), default="healthy")
        last_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
        last_success_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
        last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
        retry_count: Mapped[int] = mapped_column(Integer, default=0)
        records_fetched: Mapped[int] = mapped_column(Integer, default=0)
        rate_limit_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    class AIModel(Base):
        __tablename__ = "models"
        id: Mapped[str] = mapped_column(String(200), primary_key=True)
        canonical_slug: Mapped[str] = mapped_column(String(220), index=True, nullable=False)
        name: Mapped[str] = mapped_column(String(220), nullable=False)
        developer_slug: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
        hugging_face_id: Mapped[str | None] = mapped_column(String(220), index=True, nullable=True)
        description: Mapped[str | None] = mapped_column(Text, nullable=True)
        model_type: Mapped[str] = mapped_column(String(30), index=True, nullable=False)
        license_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
        commercial_use: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
        weights_available: Mapped[bool] = mapped_column(Boolean, default=False)
        api_available: Mapped[bool] = mapped_column(Boolean, default=True)
        local_deploy_support: Mapped[bool] = mapped_column(Boolean, default=False)
        gguf_available: Mapped[bool] = mapped_column(Boolean, default=False)
        release_date: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
        knowledge_cutoff: Mapped[str | None] = mapped_column(String(40), nullable=True)
        official_url: Mapped[str | None] = mapped_column(Text, nullable=True)
        source_slug: Mapped[str | None] = mapped_column(String(80), nullable=True)
        review_status: Mapped[str] = mapped_column(String(20), default="approved", index=True)
        popularity_downloads: Mapped[int | None] = mapped_column(Integer, nullable=True)
        popularity_likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
        updated_at: Mapped[str | None] = mapped_column(String(40), nullable=True)

    class Specification(Base):
        __tablename__ = "specifications"
        model_id: Mapped[str] = mapped_column(String(200), ForeignKey("models.id", ondelete="CASCADE"), primary_key=True)
        architecture: Mapped[str | None] = mapped_column(String(120), nullable=True)
        total_params_b: Mapped[float | None] = mapped_column(Float, nullable=True)
        active_params_b: Mapped[float | None] = mapped_column(Float, nullable=True)
        num_experts: Mapped[int | None] = mapped_column(Integer, nullable=True)
        context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
        max_output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
        input_modalities: Mapped[list] = mapped_column(JSON, default=list)
        output_modalities: Mapped[list] = mapped_column(JSON, default=list)
        tool_calling: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
        structured_output: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
        reasoning_mode: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
        tokenizer: Mapped[str | None] = mapped_column(String(80), nullable=True)

    class PricingRecord(Base):
        __tablename__ = "pricing"
        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        model_id: Mapped[str] = mapped_column(String(200), ForeignKey("models.id", ondelete="CASCADE"), index=True)
        provider_slug: Mapped[str] = mapped_column(String(80), default="openrouter")
        pricing_unit: Mapped[str] = mapped_column(String(60), default="usd_per_1m_tokens")
        input_price_per_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
        output_price_per_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
        cached_input_per_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
        batch_input_per_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
        reasoning_per_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
        image_price: Mapped[float | None] = mapped_column(Float, nullable=True)
        audio_price_per_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
        is_free_tier: Mapped[bool] = mapped_column(Boolean, default=False)
        effective_date: Mapped[str] = mapped_column(String(32), default=lambda: date.today().isoformat())
        source_name: Mapped[str] = mapped_column(String(120), default="OpenRouter API")
        is_latest: Mapped[bool] = mapped_column(Boolean, default=True, index=True)

    class Benchmark(Base):
        __tablename__ = "benchmarks"
        id: Mapped[str] = mapped_column(String(100), primary_key=True)
        name: Mapped[str] = mapped_column(String(150), nullable=False)
        version: Mapped[str] = mapped_column(String(60), nullable=False)
        category: Mapped[str] = mapped_column(String(40), nullable=False)
        unit: Mapped[str] = mapped_column(String(20), default="%")
        methodology: Mapped[str] = mapped_column(Text, nullable=False)
        evaluation_provider: Mapped[str] = mapped_column(String(150), nullable=False)
        source_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    class BenchmarkResult(Base):
        __tablename__ = "benchmark_results"
        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        benchmark_id: Mapped[str] = mapped_column(String(100), ForeignKey("benchmarks.id", ondelete="CASCADE"), index=True)
        model_id: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
        model_name_raw: Mapped[str] = mapped_column(String(220), nullable=False)
        score: Mapped[float | None] = mapped_column(Float, nullable=True)
        benchmark_version: Mapped[str] = mapped_column(String(60), nullable=False)
        provenance: Mapped[str] = mapped_column(String(30), nullable=False)
        evaluation_date: Mapped[str | None] = mapped_column(String(32), nullable=True)
        agent_harness: Mapped[str | None] = mapped_column(String(200), nullable=True)
        source_name: Mapped[str] = mapped_column(String(120), nullable=False)
        source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
        is_verified: Mapped[bool] = mapped_column(Boolean, default=False)

    class UpdateHistory(Base):
        __tablename__ = "update_history"
        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        job_name: Mapped[str] = mapped_column(String(100), nullable=False)
        source_slug: Mapped[str | None] = mapped_column(String(80), nullable=True)
        status: Mapped[str] = mapped_column(String(30), nullable=False)
        models_added: Mapped[int] = mapped_column(Integer, default=0)
        models_updated: Mapped[int] = mapped_column(Integer, default=0)
        prices_changed: Mapped[int] = mapped_column(Integer, default=0)
        benchmarks_added: Mapped[int] = mapped_column(Integer, default=0)
        duplicates_skipped: Mapped[int] = mapped_column(Integer, default=0)
        duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
        error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
        started_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    class UserAccount(Base):
        __tablename__ = "users"
        id: Mapped[str] = mapped_column(String(64), primary_key=True)
        email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
        display_name: Mapped[str] = mapped_column(String(150), nullable=False)
        password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
        role: Mapped[str] = mapped_column(String(20), default="user")
        created_at: Mapped[str] = mapped_column(String(40), nullable=False)

    class SavedModel(Base):
        __tablename__ = "saved_models"
        __table_args__ = (UniqueConstraint("user_id", "model_id", name="uq_user_saved_model"),)
        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True)
        model_id: Mapped[str] = mapped_column(String(200), ForeignKey("models.id", ondelete="CASCADE"))
        is_favourite: Mapped[bool] = mapped_column(Boolean, default=False)
        created_at: Mapped[str] = mapped_column(String(40), nullable=False)
