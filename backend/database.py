import os

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Extension: the DB path can be overridden (used by the automated tests so they
# never touch the real submission database). Default is the original location.
DB_PATH = os.environ.get("ECOMMERCE_DB_PATH") or os.path.join(BASE_DIR, "ecommerce.db")
DATABASE_URL = f"sqlite:///{DB_PATH}"

# connect_args={"check_same_thread": False} is required for SQLite in multithreaded FastAPI apps.
# timeout=30 makes concurrent writers wait for the lock instead of failing immediately.
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False, "timeout": 30})


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_connection, _record) -> None:
    """Enable WAL (readers never block writers) and foreign-key enforcement."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

Base = declarative_base()


def ensure_schema() -> None:
    """Add columns introduced after the original starter backend to an existing DB.

    ``create_all`` never alters existing tables, so a database created by the
    original starter code would lack ``orders.shipping_address`` and
    ``orders.created_at``. This lightweight migration adds them in place.
    """
    insp = inspect(engine)
    if "orders" not in insp.get_table_names():
        return
    existing = {col["name"] for col in insp.get_columns("orders")}
    with engine.begin() as conn:
        if "shipping_address" not in existing:
            conn.execute(text("ALTER TABLE orders ADD COLUMN shipping_address VARCHAR"))
        if "created_at" not in existing:
            conn.execute(text("ALTER TABLE orders ADD COLUMN created_at DATETIME"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
