-- What happened to the engines, with the words the dashboard shows.
CREATE OR REPLACE VIEW {gold}.bi_service_history AS
SELECT
  m.event_id,
  m.date_key,
  m.base_key,
  e.aircraft_id,
  e.engine_lifecycle_id,
  m.event_time,
  m.event_type,
  m.reason,
  CASE
    WHEN m.event_type = 'failure' THEN 'Engine failed'
    WHEN m.event_type = 'swap_started' AND m.reason = 'planned' THEN 'Planned swap started'
    WHEN m.event_type = 'swap_started' THEN 'Repair started'
    WHEN m.reason = 'planned' THEN 'Planned swap done'
    ELSE 'Repair done'
  END AS what_happened,
  m.cycles AS flights_done
FROM {gold}.fact_maintenance_event m
JOIN {gold}.dim_engine e ON e.engine_key = m.engine_key
