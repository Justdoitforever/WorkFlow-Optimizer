from sqlalchemy import inspect

from erw.db.session import _engine_for


def test_fresh_db_has_pipeline_tables(db_url):
    names = set(inspect(_engine_for(db_url)).get_table_names())
    assert {"research_run", "stage_output", "proposal", "evidence", "feedback_log"} <= names
