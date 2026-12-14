-- Availability per day and base: the share of aircraft that could fly.
CREATE OR REPLACE VIEW {gold}.kpi_fleet_daily AS
SELECT
  d.date,
  d.simulated_day,
  b.base_key,
  b.city,
  count(*) AS aircraft,
  count_if(f.status = 'available') AS available,
  round(100.0 * count_if(f.status = 'available') / count(*), 2) AS availability_pct,
  sum(f.flights) AS flights
FROM {gold}.fact_aircraft_day f
JOIN {gold}.dim_date d ON d.date_key = f.date_key
JOIN {gold}.dim_base b ON b.base_key = f.base_key
GROUP BY d.date, d.simulated_day, b.base_key, b.city
