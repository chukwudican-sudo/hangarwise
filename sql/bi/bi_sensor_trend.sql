-- Sensor trends for one engine at a time: how far each sensor is from a healthy engine in the same
-- flying condition, averaged over five flights. Zero is healthy.
CREATE OR REPLACE VIEW {gold}.bi_sensor_trend AS
SELECT
  f.engine_lifecycle_id,
  f.aircraft_id,
  c.date_key,
  f.cycle AS flight,
  s.sensor,
  s.distance
FROM {gold}.engine_features f
JOIN {gold}.fact_engine_cycle c
  ON c.engine_lifecycle_id = f.engine_lifecycle_id AND c.cycle = f.cycle
JOIN {gold}.dim_date d ON d.date_key = c.date_key AND d.simulated_day >= 1
LATERAL VIEW stack(
  6,
  'Sensor 4', f.sensor_04_mean_5,
  'Sensor 7', f.sensor_07_mean_5,
  'Sensor 11', f.sensor_11_mean_5,
  'Sensor 12', f.sensor_12_mean_5,
  'Sensor 15', f.sensor_15_mean_5,
  'Sensor 21', f.sensor_21_mean_5
) s AS sensor, distance
WHERE s.distance IS NOT NULL
