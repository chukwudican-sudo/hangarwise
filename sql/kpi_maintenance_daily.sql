-- What happened in maintenance, per day and base.
CREATE OR REPLACE VIEW {gold}.kpi_maintenance_daily AS
SELECT
  d.date,
  d.simulated_day,
  b.base_key,
  b.city,
  count_if(m.event_type = 'failure') AS failures,
  count_if(m.event_type = 'swap_started' AND m.reason = 'planned') AS planned_swaps,
  count_if(m.event_type = 'swap_started' AND m.reason = 'failure') AS repairs
FROM {gold}.fact_maintenance_event m
JOIN {gold}.dim_date d ON d.date_key = m.date_key
JOIN {gold}.dim_base b ON b.base_key = m.base_key
GROUP BY d.date, d.simulated_day, b.base_key, b.city
