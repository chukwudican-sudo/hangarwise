-- Results of the data checks, after corrections. For days on which the gate closed first, see
-- bi_pipeline_day: the check was run again when the corrected file arrived, and then it passed.
CREATE OR REPLACE VIEW {gold}.bi_quality AS
SELECT
  q.date_key,
  q.base_key,
  q.scope,
  q.check_name,
  initcap(replace(q.check_name, '_', ' ')) AS check_title,
  q.severity,
  q.passed,
  q.rows_checked,
  q.rows_affected
FROM {gold}.fact_dq_check q
WHERE q.severity <> 'info'
