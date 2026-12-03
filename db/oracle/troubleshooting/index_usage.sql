-- index_usage.sql - how much each index of a schema is used (Index Usage Tracking,
-- 12.2+ / 19c / 23ai; SQL*Plus / SQLcl, prompts for &owner).
--
-- Purpose : every index costs redo, undo and buffer changes on each insert of the
--           charging path. Find indexes that are never or rarely used for access and are
--           candidates for removal, and confirm that the expected ones are used.
-- When    : capacity and write-amplification reviews, after adding an index, before
--           dropping one.
-- Reading : TOTAL_ACCESS_COUNT NULL = no usage recorded since tracking started. Do not
--           drop on this alone:
--             * BACKS_CONSTRAINT = Y (primary key / unique) or FK_LEADING = Y (leading
--               column of a foreign key: prevents TM locks on parent changes) indexes are
--               needed even if never used for access;
--             * tracking is sampled by default and flushed about every 15 minutes, so a
--               rarely used index can be missed; look at a full business cycle
--               (month-end, billing runs);
--             * make it INVISIBLE first, watch, then drop.
-- Notes   : DBA_INDEX_USAGE is cumulative since the index was created or tracking began;
--           V$INDEX_USAGE_INFO shows the tracking state and last flush time.
-- Privs   : SELECT on DBA_INDEXES, DBA_INDEX_USAGE, DBA_CONSTRAINTS, DBA_IND_COLUMNS,
--           DBA_CONS_COLUMNS and DBA_SEGMENTS (SELECT_CATALOG_ROLE).
-- Licence : none (Index Usage Tracking is a base feature).
SELECT i.table_name                                               AS table_name,
       i.index_name                                               AS index_name,
       i.uniqueness                                               AS uniqueness,
       ROUND(NVL(seg.bytes, 0) / 1048576, 1)                      AS size_mb,
       u.total_access_count                                       AS total_access_count,
       u.total_exec_count                                         AS total_exec_count,
       u.total_rows_returned                                      AS total_rows_returned,
       u.last_used                                                AS last_used,
       CASE WHEN EXISTS (SELECT 1
                           FROM dba_constraints c
                          WHERE c.owner = i.owner
                            AND c.index_name = i.index_name
                            AND c.constraint_type IN ('P', 'U'))
            THEN 'Y' ELSE 'N' END                                 AS backs_constraint,
       CASE WHEN EXISTS (SELECT 1
                           FROM dba_ind_columns ic
                           JOIN dba_cons_columns cc
                             ON cc.owner = i.owner
                            AND cc.table_name = i.table_name
                            AND cc.column_name = ic.column_name
                            AND cc.position = 1
                           JOIN dba_constraints fk
                             ON fk.owner = cc.owner
                            AND fk.constraint_name = cc.constraint_name
                            AND fk.constraint_type = 'R'
                          WHERE ic.index_owner = i.owner
                            AND ic.index_name = i.index_name
                            AND ic.column_position = 1)
            THEN 'Y' ELSE 'N' END                                 AS fk_leading
  FROM dba_indexes i
  LEFT JOIN dba_index_usage u
    ON u.owner = i.owner
   AND u.name = i.index_name
  LEFT JOIN (SELECT owner, segment_name, SUM(bytes) AS bytes
               FROM dba_segments
              WHERE segment_type LIKE 'INDEX%'
              GROUP BY owner, segment_name) seg
    ON seg.owner = i.owner
   AND seg.segment_name = i.index_name
 WHERE i.owner = UPPER('&owner')
 ORDER BY NVL(u.total_access_count, 0), size_mb DESC, i.table_name, i.index_name
/
