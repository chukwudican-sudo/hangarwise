"""Fails on purpose. Airflow must report this run as failed, not as a success."""

raise RuntimeError("This job is broken on purpose, to prove that failures are reported.")
