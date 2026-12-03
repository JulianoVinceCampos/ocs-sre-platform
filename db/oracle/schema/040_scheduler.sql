-- 040_scheduler.sql - OCS_HOUSEKEEPING job: abmf_pkg.run_housekeeping every minute.
--
-- Requires the CREATE JOB system privilege. Application users created with only
-- CONNECT/RESOURCE do not have it; in that case the block reports why the job was not
-- created and succeeds, because ocs-server runs an application-level reservation sweeper
-- that covers expiry. Grant CREATE JOB and re-run this file to move expiry into the
-- database (the preferred setup: it keeps working when every OCS node is down).
--
-- Notes:
--   * DBMS_SCHEDULER never starts a run of a job while the previous run is still active,
--     so a slow sweep cannot pile up; abmf_pkg is also safe against the application
--     sweeper running at the same time (FOR UPDATE SKIP LOCKED).
--   * The job runs with the NLS settings captured here; abmf_pkg only uses UTC
--     timestamps and binary ordering, so it does not depend on them.
--   * Run history: USER_SCHEDULER_JOB_RUN_DETAILS (STATUS, ERROR#, OUTPUT). With one run
--     per minute, consider logging_level FAILED_RUNS in production to limit history size.
DECLARE
  e_scheduler_privileges EXCEPTION;
  PRAGMA EXCEPTION_INIT(e_scheduler_privileges, -27486);
  e_insufficient_privileges EXCEPTION;
  PRAGMA EXCEPTION_INIT(e_insufficient_privileges, -1031);
BEGIN
  DBMS_SCHEDULER.CREATE_JOB(
    job_name        => 'OCS_HOUSEKEEPING',
    job_type        => 'STORED_PROCEDURE',
    job_action      => 'ABMF_PKG.RUN_HOUSEKEEPING',
    start_date      => SYSTIMESTAMP,
    repeat_interval => 'FREQ=MINUTELY;INTERVAL=1',
    enabled         => FALSE,
    auto_drop       => FALSE,
    comments        => 'OCS: expire orphaned credit reservations and purge closed ones');
  DBMS_SCHEDULER.ENABLE('OCS_HOUSEKEEPING');
EXCEPTION
  WHEN e_scheduler_privileges OR e_insufficient_privileges THEN
    DBMS_OUTPUT.PUT_LINE(
      'OCS_HOUSEKEEPING job not created: missing CREATE JOB privilege ('
      || SQLERRM || '). Reservation expiry is covered by the application-level sweeper '
      || 'in ocs-server; grant CREATE JOB and re-run 040_scheduler.sql to schedule '
      || 'abmf_pkg.run_housekeeping in the database.');
END;
/
