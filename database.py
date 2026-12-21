"""SQLAlchemy database session setup (SQLite local dev / PostgreSQL Supabase prod)."""

from __future__ import annotations

try:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import DeclarativeBase, sessionmaker

    HAS_SQLALCHEMY = True
except ImportError:
    HAS_SQLALCHEMY = False

from backend.config import DATA_DIR, settings

if HAS_SQLALCHEMY:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    _connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
    engine = create_engine(settings.database_url, connect_args=_connect_args, pool_pre_ping=True)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    class Base(DeclarativeBase):
        pass

    def get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

else:
    engine = None
    SessionLocal = None
    Base = object  # type: ignore[misc,assignment]

    def get_db():
        raise RuntimeError(
            "SQLAlchemy is not installed. Run `pip install -r requirements.txt` "
            "or use `python backend/standalone_server.py` (zero-dependency SQLite mode)."
        )
