-- Every evening's prediction for every flying engine, in words that a dashboard can use.
CREATE OR REPLACE VIEW {gold}.bi_engine_health AS
SELECT
  p.date_key,
  p.base_key,
  e.aircraft_id,
  p.engine_lifecycle_id,
  p.last_cycle AS flights_done,
  p.rul_p10,
  p.rul_p50,
  p.rul_p90,
  p.rul_p90 - p.rul_p10 AS range_width,
  p.days_p10,
  p.days_p50,
  p.health_band,
  -- So that the bands sort by urgency and not by alphabet.
  CASE p.health_band WHEN 'act now' THEN 1 WHEN 'watch' THEN 2 ELSE 3 END AS band_order,
  p.days_p10 <= 7 AS due_7_days,
  p.days_p10 <= 30 AS due_30_days,
  p.reason_1,
  p.reason_2,
  p.reason_3,
  p.model_version
FROM {gold}.fact_rul_prediction p
JOIN {gold}.dim_engine e ON e.engine_key = p.engine_key
-- A day can be predicted again later by a newer model. Show what was known that evening.
WHERE p.model_version = (
  SELECT min(first.model_version) FROM {gold}.fact_rul_prediction first
  WHERE first.date_key = p.date_key
)
