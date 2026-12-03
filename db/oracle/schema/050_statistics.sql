-- 050_statistics.sql - optimizer statistics preferences for the ABMF tables.
--
-- Preferences are stored per table and honoured by every gather, including the automatic
-- maintenance-window task, so the strategy lives with the schema instead of in a script
-- someone has to remember. Setting preferences only needs ownership of the table.
--
--   ledger, cdr   INCREMENTAL: global statistics are derived from per-partition synopses,
--                 so a gather only reads the partitions that changed (today's / this
--                 month's) instead of the whole history. Harmless if 010_tables.sql fell
--                 back to heap tables.
--   reservation   Frequency histogram on STATUS: closed reservations (kept 7 days) vastly
--                 outnumber ACTIVE ones. Without the histogram the optimizer assumes a
--                 uniform 1/4 per status and may full-scan for the expiry sweep instead of
--                 using ix_reservation_status_exp. The predicates on status are literals,
--                 so the histogram is used without bind peeking issues.
-- See db/oracle/README.md (statistics strategy) for volatile tables and pending statistics.
BEGIN
  DBMS_STATS.SET_TABLE_PREFS(ownname => USER, tabname => 'LEDGER',
                             pname => 'INCREMENTAL', pvalue => 'TRUE');
  DBMS_STATS.SET_TABLE_PREFS(ownname => USER, tabname => 'CDR',
                             pname => 'INCREMENTAL', pvalue => 'TRUE');
  DBMS_STATS.SET_TABLE_PREFS(ownname => USER, tabname => 'RESERVATION',
                             pname => 'METHOD_OPT',
                             pvalue => 'FOR ALL COLUMNS SIZE AUTO FOR COLUMNS SIZE 254 STATUS');
END;
/
