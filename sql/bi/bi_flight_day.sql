-- Flights per day and base, and how many of their readings arrived late. Late means more than an hour
-- and a minute after the flight, because files land every hour. Same rule as kpi_headline.
CREATE OR REPLACE VIEW {gold}.bi_flight_day AS
SELECT
  f.date_key,
  f.base_key,
  count(*) AS flights,
  count_if(f.hours_to_arrive > 61 / 60) AS late_readings
FROM {gold}.fact_engine_cycle f
JOIN {gold}.dim_date d ON d.date_key = f.date_key
WHERE d.simulated_day >= 1
GROUP BY f.date_key, f.base_key
