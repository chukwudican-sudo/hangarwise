"""The clustering benchmark's queries. The rest of it talks to Databricks."""

from benchmarks.clustering import QUERY_DAYS, REPEATS, queries, spread_out


def test_every_run_asks_about_another_engine_and_day_so_none_comes_from_the_cache():
    engines = spread_out([f"E{i:03}" for i in range(100)], REPEATS)
    assert len(set(engines)) == len(set(QUERY_DAYS)) == REPEATS
    pairs = zip(engines, QUERY_DAYS, strict=True)
    texts = [queries("t", engine, day, f"tag{i}") for i, (engine, day) in enumerate(pairs)]
    for name in ("one engine", "one day"):
        assert len({text[name] for text in texts}) == REPEATS


def test_engines_are_spread_through_the_whole_list():
    assert spread_out(["d", "a", "c", "b", "e", "f"], 3) == ["a", "c", "e"]


def test_the_queries_read_the_given_table_engine_and_day():
    asked = queries("catalog.schema.copy", "E1#3", "2026-02-05", "abc")
    assert all(" FROM catalog.schema.copy " in text for text in asked.values())
    assert "engine_lifecycle_id = 'E1#3'" in asked["one engine"]
    assert "event_time >= '2026-02-05'" in asked["one day"]


def test_the_tag_is_part_of_every_answer():
    asked = queries("t", "E1", "2026-02-05", "abc123")
    assert all(text.startswith("SELECT 'abc123' AS tag, ") for text in asked.values())
