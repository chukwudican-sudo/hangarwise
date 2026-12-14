-- Every evening's plan in a few numbers, per base and what-if scenario. For the planning page.
CREATE OR REPLACE VIEW {gold}.kpi_plan_daily AS
SELECT
  s.date_key,
  s.scenario_key,
  s.base_key,
  s.status,
  s.gap,
  s.shortfall,
  s.status IN ('kept_yesterday', 'most_urgent_first') AS is_fallback,
  s.swaps,
  coalesce(p.swaps_7_days, 0) AS swaps_7_days,
  p.first_start,
  coalesce(p.expected_cost, 0) AS expected_cost
FROM {gold}.fact_plan_status s
LEFT JOIN (
  SELECT
    date_key,
    scenario_key,
    base_key,
    -- The plan is made in the evening, so its first day is tomorrow.
    count_if(start_date <= date_add(to_date(cast(date_key AS STRING), 'yyyyMMdd'), 7))
      AS swaps_7_days,
    min(start_date) AS first_start,
    round(sum(cost), 2) AS expected_cost
  FROM {gold}.fact_maintenance_plan
  GROUP BY date_key, scenario_key, base_key
) p
  ON p.date_key = s.date_key AND p.scenario_key = s.scenario_key AND p.base_key = s.base_key
