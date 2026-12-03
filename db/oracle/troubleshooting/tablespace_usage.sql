-- tablespace_usage.sql - space used versus the maximum size each tablespace can reach.
--
-- Purpose : a full tablespace stops the OCS: inserts into LEDGER/CDR/RESERVATION fail
--           (ORA-01653 / ORA-01688) and every CCR that debits fails with it.
-- When    : CCR errors (5012) together with ORA-016xx in the application log, during
--           capacity reviews, and before a large data load or index rebuild.
-- Reading : MAX_MB already includes AUTOEXTEND up to MAXSIZE, so USED_PCT is the real
--           headroom. Above 85% plan growth; above 95% act now (add a datafile or raise
--           MAXSIZE, then purge old CDR partitions with DROP PARTITION). UNDO shows
--           unexpired undo as used; TEMP usage is transient.
-- Privs   : SELECT on DBA_TABLESPACE_USAGE_METRICS and DBA_TABLESPACES
--           (SELECT_CATALOG_ROLE). In a PDB it reports that PDB's tablespaces.
-- Licence : none.
SELECT m.tablespace_name                                       AS tablespace_name,
       ROUND(m.used_space * t.block_size / 1048576)            AS used_mb,
       ROUND(m.tablespace_size * t.block_size / 1048576)       AS max_mb,
       ROUND(m.used_percent, 2)                                AS used_pct
  FROM dba_tablespace_usage_metrics m
  JOIN dba_tablespaces t
    ON t.tablespace_name = m.tablespace_name
 ORDER BY m.used_percent DESC
/
