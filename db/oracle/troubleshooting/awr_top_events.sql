-- awr_top_events.sql - top timed events between two AWR snapshots (prompts for
-- &begin_snap and &end_snap; SQL*Plus / SQLcl).
--
-- Purpose : the "Top Timed Events" section of an AWR report as a query, for a past
--           window (yesterday's peak, the incident of last night) when ASH in memory has
--           already aged out.
-- When    : post-incident analysis and before/after comparisons (deploy, storage change,
--           statistics change). List snapshots with:
--           SELECT snap_id, begin_interval_time FROM dba_hist_snapshot ORDER BY snap_id
-- Reading : PCT_DB_TIME is the share of DB time; DB CPU is included as a pseudo-event.
--           For OCS the healthy profile is DB CPU first with small, fast commit and
--           single-block read waits; log file sync or enq: TX near the top explains a
--           CCR latency regression.
-- Notes   : both snapshots must belong to the same instance startup (counters restart
--           at startup); otherwise the query returns no rows. Uses the DBID of
--           V$DATABASE: run in CDB$ROOT or a non-CDB; for PDB-level AWR snapshots
--           (AWR_PDB_AUTOFLUSH_ENABLED) use V$DATABASE.CON_DBID instead.
-- Privs   : SELECT on DBA_HIST_* (SELECT_CATALOG_ROLE).
-- Licence : AWR (DBA_HIST_*) is part of the Oracle Diagnostics Pack, an Enterprise
--           Edition option. Querying these views counts as usage. Without the pack use
--           Statspack or diff two runs of log_file_sync.sql / V$SYSTEM_EVENT.
WITH ctx AS (
  SELECT d.dbid, i.instance_number
    FROM v$database d
   CROSS JOIN v$instance i
),
same_startup AS (
  SELECT 1 AS ok
    FROM dba_hist_snapshot sn
    JOIN ctx ON ctx.dbid = sn.dbid AND ctx.instance_number = sn.instance_number
   WHERE sn.snap_id IN (&begin_snap, &end_snap)
  HAVING COUNT(*) = 2 AND COUNT(DISTINCT sn.startup_time) = 1
),
db_time AS (
  SELECT e.value - b.value AS us
    FROM dba_hist_sys_time_model b
    JOIN dba_hist_sys_time_model e
      ON e.dbid = b.dbid AND e.instance_number = b.instance_number
     AND e.stat_id = b.stat_id
    JOIN ctx ON ctx.dbid = b.dbid AND ctx.instance_number = b.instance_number
   WHERE b.snap_id = &begin_snap
     AND e.snap_id = &end_snap
     AND b.stat_name = 'DB time'
),
events AS (
  SELECT e.event_name,
         e.wait_class,
         e.total_waits - b.total_waits             AS waits,
         e.time_waited_micro - b.time_waited_micro AS us
    FROM dba_hist_system_event b
    JOIN dba_hist_system_event e
      ON e.dbid = b.dbid AND e.instance_number = b.instance_number
     AND e.event_id = b.event_id
    JOIN ctx ON ctx.dbid = b.dbid AND ctx.instance_number = b.instance_number
   WHERE b.snap_id = &begin_snap
     AND e.snap_id = &end_snap
     AND e.wait_class <> 'Idle'
  UNION ALL
  SELECT 'DB CPU', 'CPU', NULL, e.value - b.value
    FROM dba_hist_sys_time_model b
    JOIN dba_hist_sys_time_model e
      ON e.dbid = b.dbid AND e.instance_number = b.instance_number
     AND e.stat_id = b.stat_id
    JOIN ctx ON ctx.dbid = b.dbid AND ctx.instance_number = b.instance_number
   WHERE b.snap_id = &begin_snap
     AND e.snap_id = &end_snap
     AND b.stat_name = 'DB CPU'
)
SELECT ev.event_name                                      AS event,
       ev.wait_class                                      AS wait_class,
       ev.waits                                           AS waits,
       ROUND(ev.us / 1e6, 1)                              AS time_s,
       ROUND(ev.us / 1000 / NULLIF(ev.waits, 0), 3)       AS avg_wait_ms,
       ROUND(100 * ev.us / NULLIF(dt.us, 0), 2)           AS pct_db_time
  FROM events ev
 CROSS JOIN db_time dt
 CROSS JOIN same_startup
 WHERE ev.us > 0
 ORDER BY ev.us DESC
 FETCH FIRST 15 ROWS ONLY
/
