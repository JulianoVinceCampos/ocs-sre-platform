-- hot_segments.sql - segments with the most contention and change activity.
--
-- Purpose : name the table or index behind row lock waits, ITL waits and buffer busy
--           waits (hot account rows, right-hand index growth, too few ITL slots).
-- When    : wait_events_ash.sql or v$session show enq: TX - row lock contention,
--           enq: TX - allocate ITL entry or buffer busy waits and the object is unknown.
-- Reading : top 10 segments per statistic.
--           row lock waits on SUBSCRIBER / BALANCE_BUCKET -> hot account (one row,
--           many concurrent CCRs); see docs/runbooks/oracle-performance.md.
--           ITL waits -> raise INITRANS (needs a segment rebuild for existing blocks).
--           buffer busy waits on an index -> right-hand insert hot spot (sequence-like
--           keys); on a table -> concurrent changes to the same blocks.
-- Notes   : cumulative since the segment was loaded in the instance; compare two runs.
--           On databases with many segments V$SEGSTAT (by statistic#) is cheaper.
-- Privs   : SELECT on V$SEGMENT_STATISTICS (SELECT_CATALOG_ROLE or a direct grant).
-- Licence : none.
SELECT owner                AS owner,
       object_name          AS object_name,
       statistic_name       AS statistic_name,
       value                AS value
  FROM (SELECT ss.owner,
               ss.object_name || NVL2(ss.subobject_name, ':' || ss.subobject_name, NULL)
                 AS object_name,
               ss.statistic_name,
               ss.value,
               ROW_NUMBER() OVER (PARTITION BY ss.statistic_name ORDER BY ss.value DESC) AS rn
          FROM v$segment_statistics ss
         WHERE ss.statistic_name IN ('row lock waits',
                                     'ITL waits',
                                     'buffer busy waits',
                                     'gc buffer busy',
                                     'db block changes')
           AND ss.value > 0)
 WHERE rn <= 10
 ORDER BY statistic_name, value DESC
/
