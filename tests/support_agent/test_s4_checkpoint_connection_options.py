"""The official saver must see the actual SQLAlchemy connection scope/options."""

from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from techresearch.support.checkpoints import SupportGraphSaver


def test_real_saver_preserves_query_spaces_plus_and_session_scope(session_factory):
    original = session_factory.kw["bind"].url
    application = "checkpoint scope + literal%value"
    url = original.update_query_dict({
        "options": "-csearch_path=public -cstatement_timeout=45000",
        "application_name": application,
    })
    engine = create_engine(url)
    sessions = sessionmaker(engine, expire_on_commit=False)
    claim = SimpleNamespace(owner_id="test-owner", run_id="test-run", attempt=1)
    try:
        with engine.connect() as connection:
            expected = {key: connection.exec_driver_sql("SHOW " + key).scalar_one()
                        for key in ("search_path", "statement_timeout", "application_name")}
        assert expected == {"search_path": "public", "statement_timeout": "45s", "application_name": application}
        with SupportGraphSaver(sessions, claim) as saver:
            observed = {key: saver.conn.execute("SHOW " + key).fetchone()[key]
                        for key in expected}
            assert observed == expected
        assert engine.pool.checkedout() == 0
    finally:
        engine.dispose()
