-- blocking_sessions.sql - blocking trees: root blockers and every session queued behind.
--
-- Purpose : explain "enq: TX - row lock contention" (hot account on SUBSCRIBER or
--           BALANCE_BUCKET, a stuck batch, an idle-in-transaction connection).
-- When    : ASH or v$session shows sessions waiting on enqueues / row locks, or CCR
--           latency rises for a subset of subscribers only.
-- Reading : LVL 1 is the root blocker. A root with EVENT "SQL*Net message from client"
--           is idle inside an open transaction: the problem is in the client (pool, retry
--           loop, missing commit), not in the database. OBJECT_NAME is the segment the
--           waiter is trying to lock (ROW_WAIT_OBJ#).
-- Notes   : V$ views are not read-consistent, so V$SESSION is materialised once and the
--           tree is built from that snapshot. Single instance; on RAC use GV$SESSION and
--           BLOCKING_INSTANCE. NOCYCLE tolerates a deadlock caught mid-resolution.
-- Privs   : SELECT on V$SESSION (SELECT_CATALOG_ROLE or a direct grant); ALL_OBJECTS only
--           resolves objects visible to the current user.
-- Licence : none.
WITH sess AS (
  SELECT /*+ MATERIALIZE */
         s.sid, s.serial#, s.username, s.blocking_session, s.event, s.state,
         s.wait_time_micro, s.sql_id, s.row_wait_obj#
    FROM v$session s
),
tree AS (
  SELECT LEVEL                                          AS lvl,
         sid                                            AS sid,
         serial#                                        AS serial,
         username                                       AS username,
         blocking_session                               AS blocking_session,
         event                                          AS event,
         CASE WHEN state = 'WAITING'
              THEN ROUND(wait_time_micro / 1e6, 1) END  AS seconds_in_wait,
         sql_id                                         AS sql_id,
         row_wait_obj#                                  AS row_wait_obj,
         SYS_CONNECT_BY_PATH(LPAD(sid, 8, '0'), '/')    AS tree_path
    FROM sess
   START WITH blocking_session IS NULL
          AND sid IN (SELECT blocking_session FROM sess)
 CONNECT BY NOCYCLE PRIOR sid = blocking_session
)
SELECT t.lvl,
       t.sid,
       t.serial,
       t.username,
       t.blocking_session,
       t.event,
       t.seconds_in_wait,
       t.sql_id,
       o.object_name AS object_name
  FROM tree t
  LEFT JOIN all_objects o
    ON o.object_id = t.row_wait_obj
 ORDER BY t.tree_path
/
