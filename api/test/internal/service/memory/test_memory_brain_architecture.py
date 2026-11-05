"""脑启发架构验收：里程碑时间线 / 冷层再巩固 / 历史画像 / 统一曲线。"""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.service.memory.diary_timeline import DiaryTimeline
from internal.service.memory.profile_as_of import ProfileAsOfService, resolve_as_of
from internal.service.memory.retriever import MemoryRetriever


class _Result:
    def __init__(self, rows=None, single=None):
        self._rows = rows or []
        self._single = single

    def data(self):
        return self._rows

    def single(self):
        return self._single

    def consume(self):
        return self


class _Session:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def run(self, cypher, *args, **kwargs):
        self.calls.append((cypher, kwargs))
        return self.handler(cypher, kwargs)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Driver:
    def __init__(self, session):
        self.session_obj = session

    def session(self):
        return self.session_obj


def test_timeline_includes_milestone_episode():
    def handler(cypher, params):
        if "MATCH (n:Episode)" in cypher:
            return _Result(
                rows=[
                    {
                        "node_id": "m1",
                        "day": "2023-05-01",
                        "digest_kind": "milestone",
                        "period_start": "2023-05-01",
                        "period_end": "2023-05-01",
                        "content": "我手机丢了",
                    }
                ]
            )
        return _Result(rows=[])

    driver = _Driver(_Session(handler))
    tl = DiaryTimeline(driver)
    entries = tl.query(
        MemoryOwnerKey.for_user(uuid4()).to_key(),
        start_day="2023-05-01",
        end_day="2023-05-02",
    )

    assert [e["digest_kind"] for e in entries] == ["milestone"]
    assert "2023-05-01 里程碑" in DiaryTimeline.assemble(entries)


def test_reconsolidate_cold_nodes_promotes_and_mirrors_pg():
    from internal.service.memory.ledger_writer import LedgerWriter

    captured = {}

    def handler(cypher, params):
        captured["cypher"] = cypher
        captured["params"] = params
        return _Result(single={"promoted": 1})

    driver = _Driver(_Session(handler))

    class _DBSession:
        def execute(self, statement, params):
            captured["pg"] = (str(statement), params)

        def commit(self):
            captured["committed"] = True

        def rollback(self):
            pass

    class _DB:
        session = _DBSession()

    writer = LedgerWriter(db=_DB())
    writer._get_driver = lambda: driver
    owner = MemoryOwnerKey.for_user(uuid4()).to_key()

    promoted = writer.reconsolidate_cold_nodes(owner, ["n1"])

    assert promoted == 1
    assert "storage_tier = 'hot'" in captured["cypher"]
    assert "reconsolidated_at" in captured["cypher"]
    assert "storage_tier" in captured["pg"][0]
    assert captured.get("committed") is True


def test_profile_as_of_uses_historical_window_and_renders():
    def handler(cypher, params):
        assert "created_at <= $created_to" in cypher
        return _Result(
            rows=[
                {
                    "category": "preference",
                    "polarity": "positive",
                    "content": "我喜欢摇滚",
                    "summary": "喜欢摇滚",
                    "created_at": "2022-01-01T00:00:00+00:00",
                    "salience_score": 0.6,
                }
            ]
        )

    driver = _Driver(_Session(handler))
    service = ProfileAsOfService(driver)
    as_of = datetime(2023, 5, 1, tzinfo=UTC)

    text = service.summarize(MemoryOwnerKey.for_user(uuid4()).to_key(), as_of)

    assert "当时的你 · 2023-05" in text
    assert "喜欢摇滚" in text


def test_resolve_as_of_distinguishes_activity_from_profile():
    now = datetime(2026, 11, 5, tzinfo=UTC)

    assert resolve_as_of("三年前的我是什么样的", now) == datetime(2023, 11, 5, tzinfo=UTC)
    assert resolve_as_of("去年我做了什么", now) is None
    assert resolve_as_of("我昨天做了什么", now) is None


def test_retriever_decay_honors_permanent_milestone():
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    old = (datetime.now(UTC) - timedelta(days=1000)).isoformat()

    assert retriever._time_decay(old) <= 0.0101
    assert (
        retriever._time_decay(
            old, metadata={"importance": "milestone", "retention": "permanent"}
        )
        == 1.0
    )
