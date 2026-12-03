-- stale_reservations.sql - reservations past their expiry, per status.
--
-- Purpose : check both housekeeping duties of abmf_pkg in one query.
--           ACTIVE row    -> reservations that should already have been expired: they
--                            hold balance (balance_bucket.reserved) that subscribers
--                            cannot use. CNT should be near 0 and OLDEST_EXPIRES_AT
--                            within a couple of minutes of now (job runs every minute).
--           closed rows   -> COMMITTED / RELEASED / EXPIRED waiting for the purge; an
--                            OLDEST_EXPIRES_AT older than 7 days means the purge is not
--                            running and the table and its indexes keep growing.
-- When    : OCSReservationExpirySpike, subscribers reporting "no balance" while the
--           wallet looks funded, or after an OCS node crash.
-- Next    : USER_SCHEDULER_JOBS / USER_SCHEDULER_JOB_RUN_DETAILS for OCS_HOUSEKEEPING
--           (see docs/runbooks/oracle-performance.md).
-- Notes   : reads the application table RESERVATION (run as the schema owner or with
--           the owner as current schema); OLDEST_EXPIRES_AT is UTC.
-- Privs   : SELECT on RESERVATION.
-- Licence : none.
SELECT r.status           AS status,
       COUNT(*)           AS cnt,
       MIN(r.expires_at)  AS oldest_expires_at
  FROM reservation r
 WHERE r.expires_at < SYS_EXTRACT_UTC(SYSTIMESTAMP)
 GROUP BY r.status
 ORDER BY CASE r.status WHEN 'ACTIVE' THEN 0 ELSE 1 END, r.status
/
