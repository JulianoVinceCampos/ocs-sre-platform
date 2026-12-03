-- redo_generation.sql - redo rate per hour and the sessions generating redo now
-- (two statements; SQL*Plus / SQLcl).
--
-- Purpose : redo volume and commit rate drive "log file sync", which every OCS debit
--           pays at COMMIT. Size the online redo logs and find who generates redo.
-- When    : log_file_sync.sql shows high commit latency or log file switch waits; a
--           batch (purge, data fix, reload) overlaps a CCR latency spike.
-- Reading : statement 1 - log switches per hour in the last 24 h. More than about 4 per
--           hour at peak means the online logs are too small (each switch triggers a
--           checkpoint and can stall commits on "log file switch"). APPROX_REDO_MB
--           assumes full logs, so it is an upper bound.
--           statement 2 - top sessions by redo since logon. REDO_KB_PER_COMMIT of a few
--           KB with a huge COMMITS count is the row-by-row commit pattern (fine for the
--           CCR path, wrong for a batch); a single module with GBs of redo is usually a
--           mass DELETE that should be a DROP PARTITION.
-- Privs   : SELECT on V$LOG_HISTORY, V$LOG, V$SESSTAT, V$STATNAME and V$SESSION
--           (SELECT_CATALOG_ROLE or direct grants).
-- Licence : none.
SELECT TRUNC(h.first_time, 'HH24')                         AS hour_start,
       COUNT(*)                                            AS log_switches,
       ROUND(COUNT(*) * MAX(l.avg_bytes) / 1048576)        AS approx_redo_mb
  FROM v$log_history h
 CROSS JOIN (SELECT AVG(bytes) AS avg_bytes FROM v$log) l
 WHERE h.first_time > SYSDATE - 1
 GROUP BY TRUNC(h.first_time, 'HH24')
 ORDER BY hour_start
/
SELECT s.sid                                                              AS sid,
       s.serial#                                                          AS serial,
       s.username                                                         AS username,
       s.module                                                           AS module,
       s.action                                                           AS action,
       ROUND(MAX(CASE WHEN n.name = 'redo size' THEN st.value END) / 1048576, 1)
                                                                          AS redo_mb,
       MAX(CASE WHEN n.name = 'user commits' THEN st.value END)           AS commits,
       ROUND(MAX(CASE WHEN n.name = 'redo size' THEN st.value END)
             / NULLIF(MAX(CASE WHEN n.name = 'user commits' THEN st.value END), 0)
             / 1024, 1)                                                   AS redo_kb_per_commit
  FROM v$sesstat st
  JOIN v$statname n
    ON n.statistic# = st.statistic#
  JOIN v$session s
    ON s.sid = st.sid
 WHERE n.name IN ('redo size', 'user commits')
   AND s.type = 'USER'
 GROUP BY s.sid, s.serial#, s.username, s.module, s.action
 ORDER BY redo_mb DESC NULLS LAST
 FETCH FIRST 20 ROWS ONLY
/
