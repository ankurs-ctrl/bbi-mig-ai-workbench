from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import SimpleNamespace
from uuid import uuid4
from app.core.config import Settings
from app.core.conversation_memory import ConversationMemoryService


def test_concurrent_page_requests_do_not_repeat_storage_bootstrap():
    entered, release = Event(), Event()
    queries, lock = [], Lock()
    class Session:
        def sql(self, query, *args, **kwargs):
            def collect():
                with lock:
                    queries.append(query)
                    first = len(queries) == 1
                if first:
                    entered.set()
                    assert release.wait(2)
                return []
            return SimpleNamespace(collect=collect)
    settings = Settings(_env_file=None, SNOWFLAKE_ACCOUNT='TEST', SNOWFLAKE_DATABASE='D',
        SNOWFLAKE_SCHEMA='BOOTSTRAP_' + uuid4().hex.upper())
    one, two = (ConversationMemoryService(Session(), settings) for _ in range(2))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(one.ensure_storage_exists)
        assert entered.wait(2)
        second = pool.submit(two.ensure_storage_exists)
        assert not second.done()
        release.set()
        first.result(5); second.result(5)
    count = len(queries)
    assert sum('CREATE TABLE IF NOT EXISTS' in query for query in queries) >= 10
    assert len(queries) == len(set(queries))
    two.ensure_storage_exists()
    assert len(queries) == count
