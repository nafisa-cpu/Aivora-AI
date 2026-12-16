from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


def build_engine(database_url: str | None = None):
    settings = get_settings()
    url = database_url or settings.DATABASE_URL
    is_sqlite = url.startswith("sqlite")
    kwargs = {"pool_pre_ping": True}
    if is_sqlite:
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["pool_size"] = 10
        kwargs["max_overflow"] = 20

    eng = create_engine(url, **kwargs)
    if is_sqlite:
        @event.listens_for(eng, "connect")
        def _enable_sqlite_fk(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return eng


engine = build_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    from app.models import entities  # noqa: F401
    Base.metadata.create_all(bind=engine)
    # Safely migrate new columns on existing SQLite/Postgres databases
    try:
        inspector = inspect(engine)
        if "generated_files" in inspector.get_table_names():
            cols = {c["name"] for c in inspector.get_columns("generated_files")}
            with engine.begin() as conn:
                if "conversation_id" not in cols:
                    conn.execute(text("ALTER TABLE generated_files ADD COLUMN conversation_id INTEGER"))
                if "parent_file_id" not in cols:
                    conn.execute(text("ALTER TABLE generated_files ADD COLUMN parent_file_id INTEGER"))
                if "context_json" not in cols:
                    conn.execute(text("ALTER TABLE generated_files ADD COLUMN context_json JSON"))
    except Exception:
        pass
