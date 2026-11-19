"""SQLAlchemy tables and Alembic migrations. Import table modules here so Alembic sees them."""

from erw.db import tables  # noqa: F401
from erw.db.base import Base

__all__ = ["Base"]
