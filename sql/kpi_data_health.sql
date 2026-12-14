-- Did the data pass its checks, per day? Info rows only count things, so they are left out.
CREATE OR REPLACE VIEW {gold}.kpi_data_health AS
SELECT
  d.date,
  d.simulated_day,
  count(*) AS checks,
  count_if(NOT q.passed) AS failed,
  count_if(NOT q.passed AND q.severity = 'stop') AS stopped_the_pipeline,
  sum(CASE WHEN NOT q.passed THEN q.rows_affected ELSE 0 END) AS rows_affected
FROM {gold}.fact_dq_check q
JOIN {gold}.dim_date d ON d.date_key = q.date_key
WHERE q.severity <> 'info'
GROUP BY d.date, d.simulated_day
