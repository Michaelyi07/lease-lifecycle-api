"""Environment helpers: engine/session factory, env-only configuration."""
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def database_url() -> str:
    """Configuration and credentials are read from environment variables only."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is required (set it before starting the app)")
    return url


def make_engine(url: str | None = None):
    return create_engine(url or database_url(), future=True)


def make_session_factory(url: str | None = None) -> sessionmaker:
    return sessionmaker(bind=make_engine(url), expire_on_commit=False, future=True)
