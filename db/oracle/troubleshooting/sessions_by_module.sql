-- sessions_by_module.sql - user sessions grouped by MODULE / ACTION and what they are
-- doing right now (SQL*Plus / SQLcl; prompts for &module_like, empty = all modules).
--
-- Purpose : attribute database activity to a component. The schema's housekeeping sets
--           MODULE = OCS_HOUSEKEEPING with ACTION = EXPIRE_RESERVATIONS or
--           PURGE_RESERVATIONS (abmf_pkg); application connections report the MODULE /
--           ACTION their driver sets, and DBMS_SCHEDULER sessions show the job name.
-- When    : "which component is busy or stuck?" - e.g. many ACTIVE sessions of one
--           module on the same event, connection pool exhaustion (many INACTIVE sessions
--           of one module), or a housekeeping run that overlaps a latency spike.
-- Reading : ACTIVITY is ON CPU, the wait event for active sessions, or INACTIVE. Many
--           INACTIVE sessions with an open transaction (TX_OPEN > 0) are clients holding
--           locks between calls: check blocking_sessions.sql.
-- Notes   : point-in-time; for history use ASH grouped by MODULE/ACTION (Diagnostics
--           Pack). Background processes are excluded (TYPE = 'USER').
-- Privs   : SELECT on V$SESSION (SELECT_CATALOG_ROLE or a direct grant).
-- Licence : none.
SELECT NVL(s.module, '-')                                        AS module,
       NVL(s.action, '-')                                        AS action,
       CASE
         WHEN s.status <> 'ACTIVE' THEN 'INACTIVE'
         WHEN s.state <> 'WAITING' THEN 'ON CPU'
         ELSE s.event
       END                                                       AS activity,
       COUNT(*)                                                  AS sessions,
       SUM(CASE WHEN s.taddr IS NOT NULL THEN 1 ELSE 0 END)      AS tx_open,
       MAX(s.last_call_et)                                       AS max_last_call_s
  FROM v$session s
 WHERE s.type = 'USER'
   AND NVL(s.module, '-') LIKE NVL('&module_like', '%')
 GROUP BY NVL(s.module, '-'),
          NVL(s.action, '-'),
          CASE
            WHEN s.status <> 'ACTIVE' THEN 'INACTIVE'
            WHEN s.state <> 'WAITING' THEN 'ON CPU'
            ELSE s.event
          END
 ORDER BY sessions DESC, module, action
/
