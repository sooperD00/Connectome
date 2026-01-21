"""
Database connection and initialization.

Uses SQLModel (SQLAlchemy underneath). Tables created from models.py.
"""

import os
from contextlib import contextmanager
from sqlmodel import SQLModel, Session, create_engine
from coolname import generate_slug  # generate e.g. "educated-purple-lemur"

# --- Connection ---

DB_PATH = os.getenv("DB_PATH", "connectome.db")
DATABASE_URL = f"sqlite:///{DB_PATH}"

engine = create_engine(DATABASE_URL, echo=False)  # echo=True for SQL debugging


@contextmanager
def get_session():
    """
    Yield a database session, ensuring it closes after use.
    
    Usage:
        with get_session() as session:
            session.exec(select(Node).where(...))
    """
    with Session(engine) as session:
        yield session


def init_db():
    """Create all tables from SQLModel classes."""
    # Import models so SQLModel.metadata knows about them
    from models import User, Profile, Session, Node, Edge, Visit, PinnedTopic  # noqa
    SQLModel.metadata.create_all(engine)


def generate_access_key() -> str:
    """
    Generate a memorable access key like "brave-yellow-penguin".
    
    Uses coolname library (~4,500 curated words, avoids awkward combos).
    Check for collisions on insert.
    """
    return generate_slug(3)