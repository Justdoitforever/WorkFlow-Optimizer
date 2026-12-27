"""SQLAlchemy tables and Alembic migrations. Import table modules here so Alembic sees them."""

from erw.db import tables, tables_agents, tables_mna, tables_site_lab  # noqa: F401
from erw.db.base import Base

__all__ = ["Base"]
