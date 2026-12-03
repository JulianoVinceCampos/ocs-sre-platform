-- wait_events_ash.sql - where active sessions spent their time in the last 15 minutes.
--
-- Purpose : the DB time profile of the incident window. Each ASH sample is one active
--           session observed once per second, so SAMPLES approximates seconds of DB time
--           and PCT is the share of DB time per event ("ON CPU" when not waiting).
-- When    : right after confirming the DB is in the CCR latency path; it decides which
--           branch of docs/runbooks/oracle-performance.md to follow (log file sync,
--           enq: TX - row lock contention, buffer busy waits, CPU, I/O).
-- Notes   : SAMPLE_TIME is a TIMESTAMP without time zone in database server time, so the
--           window is computed from SYSDATE; comparing it with SYSTIMESTAMP would convert
--           through the session time zone and shift the window.
-- Privs   : SELECT on V$ACTIVE_SESSION_HISTORY (SELECT_CATALOG_ROLE or a direct grant).
-- Licence : ASH is part of the Oracle Diagnostics Pack (Enterprise Edition option).
--           Without the pack, use ocs-oracle-doctor --no-diag-pack, which skips this file
--           and relies on V$ views (log_file_sync.sql, blocking_sessions.sql).
SELECT CASE WHEN h.session_state = 'ON CPU' THEN 'ON CPU' ELSE h.event END       AS event,
       CASE WHEN h.session_state = 'ON CPU' THEN 'CPU' ELSE h.wait_class END     AS wait_class,
       COUNT(*)                                                                AS samples,
       ROUND(100 * RATIO_TO_REPORT(COUNT(*)) OVER (), 2)                       AS pct
  FROM v$active_session_history h
 WHERE h.sample_time > CAST(SYSDATE - INTERVAL '15' MINUTE AS TIMESTAMP)
 GROUP BY CASE WHEN h.session_state = 'ON CPU' THEN 'ON CPU' ELSE h.event END,
          CASE WHEN h.session_state = 'ON CPU' THEN 'CPU' ELSE h.wait_class END
 ORDER BY samples DESC
/
