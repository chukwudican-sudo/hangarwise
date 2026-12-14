-- Five headline numbers over the whole simulated period so far. Power BI must show the same ones.
CREATE OR REPLACE VIEW {gold}.kpi_headline AS
SELECT
  a.availability_pct,
  m.failures,
  m.planned_swaps,
  a.flights,
  c.late_pct
FROM (
  SELECT
    round(100.0 * count_if(status = 'available') / count(*), 2) AS availability_pct,
    sum(flights) AS flights
  FROM {gold}.fact_aircraft_day
) a
CROSS JOIN (
  SELECT
    count_if(event_type = 'failure') AS failures,
    count_if(event_type = 'swap_started' AND reason = 'planned') AS planned_swaps
  FROM {gold}.fact_maintenance_event
) m
CROSS JOIN (
  -- Simulated days only. History arrives in one go, long after its flights, and isn't late.
  SELECT round(100.0 * count_if(f.hours_to_arrive > 61 / 60) / count(*), 2) AS late_pct
  FROM {gold}.fact_engine_cycle f
  JOIN {gold}.dim_date d ON d.date_key = f.date_key
  WHERE d.simulated_day >= 1
) c
