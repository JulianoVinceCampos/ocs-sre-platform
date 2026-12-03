-- plan_for_sql_id.sql - actual execution plan(s) of a cursor, with runtime row counts,
-- peeked binds and the outline (SQL*Plus / SQLcl; prompts for &sql_id).
--
-- Purpose : see what a statement really does: E-Rows (estimate) versus A-Rows (actual)
--           per plan line, buffers and time per step, the bind values peeked at hard
--           parse and the full set of hints (outline) that reproduces the plan.
-- When    : after top_sql_elapsed.sql or sql_plan_changes.sql points at a SQL_ID.
-- Reading : a large E-Rows / A-Rows mismatch on a line is where the optimizer went
--           wrong (stale or missing statistics, skew without histogram, bind peeking on
--           an unrepresentative value). The outline is what you would capture in a SQL
--           Plan Management baseline to pin a known-good plan.
-- Notes   : A-Rows/A-Time/Buffers need row source statistics: STATISTICS_LEVEL = ALL for
--           the session or the /*+ GATHER_PLAN_STATISTICS */ hint; otherwise only the
--           estimates are shown with a note. Child number NULL = all child cursors.
--           In SQL*Plus run "set linesize 250 pagesize 0" first (not stored here).
-- Privs   : SELECT on V$SQL, V$SQL_PLAN, V$SQL_PLAN_STATISTICS_ALL and V$SESSION
--           (SELECT_CATALOG_ROLE).
-- Licence : none (cursor cache).
SELECT p.plan_table_output
  FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR(sql_id          => '&sql_id',
                                       cursor_child_no => NULL,
                                       format          => 'ALLSTATS LAST +PEEKED_BINDS +OUTLINE')) p
/
