-- top_sql_elapsed.sql - top 20 application SQL by total elapsed time in the cursor cache.
--
-- Purpose : find the statements that consume the database time (and therefore CCR
--           latency) and how each plan performs per execution.
-- When    : first query when CCR latency is high and the DB is suspected; re-run after a
--           deploy or statistics gather to spot a statement whose per-exec cost jumped.
-- Reading : ELAPSED_MS_PER_EXEC much higher than CPU_MS_PER_EXEC = time spent waiting
--           (locks, I/O, commit); high BUFFER_GETS_PER_EXEC for a single-row lookup =
--           wrong access path; two rows for one SQL_ID = two plans (check sql_plan_changes).
-- Notes   : cumulative since each cursor was loaded; a cursor aged out disappears. The
--           denominator is at least 1 so a long first execution still shows. Rows of
--           Oracle-maintained schemas (SYS, DBSNMP, ...) are excluded.
-- Privs   : SELECT on V$SQL and ALL_USERS (SELECT_CATALOG_ROLE or a direct grant).
-- Licence : none (cursor cache, no Diagnostics Pack).
SELECT sql_id                                                     AS sql_id,
       plan_hash_value                                            AS plan_hash_value,
       executions                                                 AS executions,
       ROUND(elapsed_us / 1000 / GREATEST(executions, 1), 3)      AS elapsed_ms_per_exec,
       ROUND(cpu_us / 1000 / GREATEST(executions, 1), 3)          AS cpu_ms_per_exec,
       ROUND(buffer_gets / GREATEST(executions, 1), 1)            AS buffer_gets_per_exec,
       ROUND(rows_processed / GREATEST(executions, 1), 1)         AS rows_per_exec,
       sql_text                                                   AS sql_text
  FROM (SELECT s.sql_id,
               s.plan_hash_value,
               SUM(s.executions)          AS executions,
               SUM(s.elapsed_time)        AS elapsed_us,
               SUM(s.cpu_time)            AS cpu_us,
               SUM(s.buffer_gets)         AS buffer_gets,
               SUM(s.rows_processed)      AS rows_processed,
               MAX(SUBSTR(s.sql_text, 1, 200)) AS sql_text
          FROM v$sql s
         WHERE s.parsing_schema_name NOT IN (SELECT u.username
                                               FROM all_users u
                                              WHERE u.oracle_maintained = 'Y')
         GROUP BY s.sql_id, s.plan_hash_value)
 ORDER BY elapsed_us DESC
 FETCH FIRST 20 ROWS ONLY
/
