"""SQLAlchemy tables and Alembic migrations. Import table modules here so Alembic sees them."""

from erw.db import (  # noqa: F401
    tables,
    tables_agents,
    tables_auto,
    tables_mna,
    tables_news,
    tables_site_lab,
)
from erw.db.base import Base

__all__ = ["Base"]
