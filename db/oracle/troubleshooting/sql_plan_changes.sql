-- sql_plan_changes.sql - plan regressions: SQL that ran with more than one plan in the
-- last &days days, with the cost of each plan (SQL*Plus / SQLcl).
--
-- Purpose : detect the classic "nothing changed but it got slow": a new plan after a
--           statistics gather, a bind-peeking hard parse with an atypical value, an
--           index change or an upgrade.
-- When    : top_sql_elapsed.sql shows a known statement with a higher per-exec cost, or
--           latency stepped up at a precise time without a deploy.
-- Reading : one row per (SQL_ID, PLAN_HASH_VALUE), worst ratio first. X_BEST_PLAN is the
--           elapsed per exec of that plan divided by the best plan of the same SQL_ID
--           (1 = best plan). A plan with X_BEST_PLAN >> 1 and a recent FIRST_SEEN is the
--           regression; pin the good plan with a SQL Plan Management baseline
--           (DBMS_SPM.LOAD_PLANS_FROM_CURSOR_CACHE or _FROM_AWR) and then fix the cause.
-- Notes   : EXECUTIONS_DELTA can be 0 for executions spanning snapshots (shown as NULL
--           ratios). PLAN_HASH_VALUE 0 (no plan, e.g. PL/SQL calls) is excluded.
-- Privs   : SELECT on DBA_HIST_SQLSTAT and DBA_HIST_SNAPSHOT (SELECT_CATALOG_ROLE).
-- Licence : AWR (DBA_HIST_*) requires the Oracle Diagnostics Pack (Enterprise Edition
--           option). Without it, compare V$SQL child cursors (top_sql_elapsed.sql shows
--           one row per plan) while the cursors are still cached.
WITH per_plan AS (
  SELECT st.sql_id,
         st.plan_hash_value,
         SUM(st.executions_delta)    AS execs,
         SUM(st.elapsed_time_delta)  AS elapsed_us,
         SUM(st.buffer_gets_delta)   AS buffer_gets,
         MIN(sn.begin_interval_time) AS first_seen,
         MAX(sn.end_interval_time)   AS last_seen
    FROM dba_hist_sqlstat st
    JOIN dba_hist_snapshot sn
      ON sn.dbid = st.dbid
     AND sn.instance_number = st.instance_number
     AND sn.snap_id = st.snap_id
   WHERE sn.begin_interval_time > CAST(SYSDATE - &days AS TIMESTAMP)
     AND st.plan_hash_value <> 0
   GROUP BY st.sql_id, st.plan_hash_value
),
ranked AS (
  SELECT p.*,
         p.elapsed_us / NULLIF(p.execs, 0)                                         AS us_per_exec,
         COUNT(*) OVER (PARTITION BY p.sql_id)                                     AS plans,
         MIN(p.elapsed_us / NULLIF(p.execs, 0)) OVER (PARTITION BY p.sql_id)       AS best_us_per_exec
    FROM per_plan p
),
scored AS (
  SELECT r.*,
         ROUND(r.us_per_exec / NULLIF(r.best_us_per_exec, 0), 1)                   AS x_best_plan,
         MAX(r.us_per_exec / NULLIF(r.best_us_per_exec, 0)) OVER (PARTITION BY r.sql_id) AS worst_ratio
    FROM ranked r
   WHERE r.plans > 1
)
SELECT s.sql_id                                        AS sql_id,
       s.plan_hash_value                               AS plan_hash_value,
       s.execs                                         AS executions,
       ROUND(s.us_per_exec / 1000, 3)                  AS elapsed_ms_per_exec,
       ROUND(s.buffer_gets / NULLIF(s.execs, 0), 1)    AS buffer_gets_per_exec,
       s.x_best_plan                                   AS x_best_plan,
       s.first_seen                                    AS first_seen,
       s.last_seen                                     AS last_seen
  FROM scored s
 ORDER BY s.worst_ratio DESC NULLS LAST, s.sql_id, s.first_seen
/
