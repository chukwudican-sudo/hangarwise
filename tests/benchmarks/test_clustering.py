"""The clustering benchmark's queries. The rest of it talks to Databricks."""

from benchmarks.clustering import queries


def test_every_run_has_its_own_text_so_no_answer_comes_from_the_result_cache():
    first, second = queries("t", "E1", 0), queries("t", "E1", 1)
    assert first.keys() == second.keys() == {"one engine", "one day"}
    assert all(first[name] != second[name] for name in first)


def test_the_queries_read_the_given_table_and_engine():
    asked = queries("catalog.schema.copy", "E1#3", 0)
    assert all(" FROM catalog.schema.copy " in text for text in asked.values())
    assert "engine_lifecycle_id = 'E1#3'" in asked["one engine"]
