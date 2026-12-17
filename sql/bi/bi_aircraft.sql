-- One row per aircraft. Its base and engine change over time, so those are in the facts.
CREATE OR REPLACE VIEW {gold}.bi_aircraft AS
SELECT DISTINCT aircraft_id, tail_number, operator, engine_model
FROM {gold}.dim_engine
