-- log_file_sync.sql - commit latency and the redo write path.
--
-- Purpose : every debit of the OCS commits, so "log file sync" (foreground waiting for
--           LGWR at COMMIT) is added to every CCR. This compares it with the I/O LGWR
--           actually does ("log file parallel write") and with redo log pressure.
-- When    : CCR p99 up while CPU is fine; ASH shows "log file sync" or Commit wait class.
-- Reading : log file sync ~ log file parallel write -> storage write latency is the cause
--           (redo on slower/shared disks, replication in the I/O path).
--           log file sync >> log file parallel write -> LGWR is starved (CPU saturation,
--           scheduling) or commits are too frequent (row-by-row commits in a batch).
--           log buffer space / log file switch (checkpoint incomplete | completion) ->
--           redo logs too small or too few for the redo rate (see redo_generation.sql).
--           For OCS, aim for an average log file sync of about 1 ms or less.
-- Notes   : V$SYSTEM_EVENT is cumulative since instance startup; diff two runs a few
--           minutes apart to see the current rate, and use
--           V$EVENT_HISTOGRAM for the tail.
-- Privs   : SELECT on V$SYSTEM_EVENT (SELECT_CATALOG_ROLE or a direct grant).
-- Licence : none.
SELECT e.event                                                          AS event,
       e.total_waits                                                    AS total_waits,
       ROUND(e.time_waited_micro / NULLIF(e.total_waits, 0) / 1000, 3)  AS avg_wait_ms
  FROM v$system_event e
 WHERE e.event IN ('log file sync',
                   'log file parallel write',
                   'log buffer space',
                   'log file switch completion',
                   'log file switch (checkpoint incomplete)',
                   'log file switch (archiving needed)')
 ORDER BY e.time_waited_micro DESC
/
