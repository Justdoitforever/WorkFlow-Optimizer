# ADR 0001: Stage pipeline foundation

Date: 2026-11-19. Status: accepted.

* Stack per blueprint 7.1: Python 3.12, uv, Dash + dash-bootstrap-components, SQLAlchemy 2 + Alembic
  on SQLite (WAL), pydantic models, pytest / ruff / mypy.
* One `stage_output` row per version. Payload frozen once out of draft; rows never deleted.
  Status lives on the row so STALE and superseded can be set without copying payloads.
* Stage N inherits all earlier approved payloads (not just N-1), so Stage 5 can read history and
  Stage 6 can read everything, as blueprint 2.4 lists. Parents pin the exact versions.
* `sent_back` added to the blueprint's status list so the third gate action is recorded.
* Proposals are decided while the version is a draft; `in_review` is for the final approve or send back.
