from pathlib import Path

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def make_engine(path: Path) -> Engine:
    return create_engine(f"sqlite:///{path}")
