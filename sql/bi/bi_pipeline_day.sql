-- One row per simulated day: did it go through, and did the quality gate stop it first?
CREATE OR REPLACE VIEW {gold}.bi_pipeline_day AS
SELECT
  cast(date_format(simulated_date, 'yyyyMMdd') AS INT) AS date_key,
  min(CASE WHEN event = 'delivered' THEN recorded_at END) AS delivered_at,
  max(CASE WHEN event = 'processed' THEN recorded_at END) AS processed_at,
  max(CASE WHEN event = 'scored' THEN recorded_at END) AS predicted_at,
  max(CASE WHEN event = 'planned' THEN recorded_at END) AS planned_at,
  count_if(event = 'gate_closed') > 0 AS gate_closed,
  count_if(event = 'corrected') > 0 AS corrected,
  -- The line after "GateClosed" says what was wrong, for example "unit_drift at YUL: ...".
  max(CASE WHEN event = 'gate_closed' THEN split(details, '\n')[1] END) AS why
FROM {gold}.pipeline_runs
WHERE simulated_run = 'backtest_seed1'
GROUP BY simulated_date
