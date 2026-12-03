-- 030_abmf_pkg.sql - ABMF housekeeping: expiry of orphaned reservations and purge of
-- closed ones.
--
-- Why this exists: an OCS node grants quota (reservation ACTIVE, units added to
-- balance_bucket.reserved) and expects a later CCR-U/CCR-T to commit or release it. If the
-- node or the session dies, the reservation would hold the subscriber's balance forever.
-- expire_reservations returns those units to the balance once expires_at has passed.
--
-- Concurrency design (deadlock-free by construction):
--   * Lock order is the application's: subscriber row, then its reservations and buckets
--     in bucket_id order. The sweeper never holds a bucket or reservation lock while
--     waiting for a subscriber lock, so the application and the sweeper cannot form a
--     cycle (ORA-00060).
--   * The sweeper never waits on a subscriber or reservation row: both are locked with
--     FOR UPDATE SKIP LOCKED. A subscriber in the middle of a CCR is simply skipped and
--     picked up on the next run, and two sweepers (DBMS_SCHEDULER job plus the
--     application-level sweeper, or two job runs) split the work instead of queueing.
--   * Expired reservations are re-read under the subscriber lock: the candidate scan is a
--     plain consistent read and may be stale by the time the lock is obtained.
--   * subscriber.version is bumped so an application transaction that read the balance
--     before the sweep fails its optimistic check and retries with fresh data.
--
-- Transaction control: both functions COMMIT per batch and therefore must be called as a
-- top-level unit of work (not inside a caller's open transaction, not from SQL).
-- Commits issued inside a PL/SQL call benefit from the PL/SQL commit-time optimisation:
-- only the last commit before the call returns waits for "log file sync".
--
-- Instrumentation: DBMS_APPLICATION_INFO sets MODULE/ACTION (visible in v$session, ASH,
-- AWR and v$sql), and CLIENT_INFO carries progress counters while the sweep runs.
CREATE OR REPLACE PACKAGE abmf_pkg AUTHID DEFINER AS

  -- MODULE reported by every housekeeping session.
  c_module CONSTANT VARCHAR2(48) := 'OCS_HOUSEKEEPING';

  -- Raised by expire_reservations after committing the rest of the work when one or more
  -- subscribers could not be processed (first error text included in the message).
  c_err_partial_failure CONSTANT PLS_INTEGER := -20010;

  -- Releases ACTIVE reservations whose expires_at is in the past (UTC): units go back to
  -- the balance (balance_bucket.reserved), the reservation becomes EXPIRED, one ledger row
  -- per allocation is written (reason EXPIRY, delta 0, service_units released) and the
  -- subscriber version is bumped. Works in batches of p_batch_size candidate reservations
  -- (oldest first), committing after each batch, until no more progress is possible.
  -- p_batch_size bounds how long subscriber rows stay locked by one batch: lower it when
  -- many subscribers expire at once and CCR latency matters more than sweep throughput.
  -- Returns the number of reservations expired.
  FUNCTION expire_reservations(p_batch_size IN PLS_INTEGER DEFAULT 500) RETURN PLS_INTEGER;

  -- Deletes COMMITTED, RELEASED and EXPIRED reservations (and their allocations) whose
  -- expires_at is older than p_older_than_days, in batches of 1000 with a commit per batch
  -- to keep undo and lock footprint small. The ledger keeps the financial history.
  -- Returns the number of reservations deleted.
  FUNCTION purge_closed_reservations(p_older_than_days IN PLS_INTEGER DEFAULT 7) RETURN PLS_INTEGER;

  -- Entry point of the OCS_HOUSEKEEPING scheduler job: expiry, then purge. The summary is
  -- written with DBMS_OUTPUT, which DBMS_SCHEDULER stores in
  -- USER_SCHEDULER_JOB_RUN_DETAILS.OUTPUT.
  PROCEDURE run_housekeeping;

END abmf_pkg;
/
CREATE OR REPLACE PACKAGE BODY abmf_pkg AS

  c_action_expire CONSTANT VARCHAR2(32) := 'EXPIRE_RESERVATIONS';
  c_action_purge  CONSTANT VARCHAR2(32) := 'PURGE_RESERVATIONS';
  c_purge_batch   CONSTANT PLS_INTEGER  := 1000;

  TYPE t_subscriber_ids  IS TABLE OF subscriber.subscriber_id%TYPE;
  TYPE t_reservation_ids IS TABLE OF reservation.reservation_id%TYPE;

  TYPE t_expired_row IS RECORD (
    reservation_id  reservation.reservation_id%TYPE,
    session_id      reservation.session_id%TYPE,
    rating_group    reservation.rating_group%TYPE
  );
  TYPE t_expired_rows IS TABLE OF t_expired_row;

  TYPE t_ledger_row IS RECORD (
    reservation_id  reservation.reservation_id%TYPE,
    session_id      reservation.session_id%TYPE,
    rating_group    reservation.rating_group%TYPE,
    bucket_id       reservation_alloc.bucket_id%TYPE,
    service_units   reservation_alloc.service_units%TYPE
  );
  TYPE t_ledger_rows IS TABLE OF t_ledger_row;

  -- Units to return per bucket. A string-indexed associative array iterates in key order
  -- (binary order under the default NLS_SORT), which gives the bucket_id lock order.
  TYPE t_units_by_bucket IS TABLE OF NUMBER INDEX BY VARCHAR2(40);

  PROCEDURE restore_module(p_module IN VARCHAR2, p_action IN VARCHAR2) IS
  BEGIN
    DBMS_APPLICATION_INFO.SET_MODULE(module_name => p_module, action_name => p_action);
  END restore_module;

  -- Expires the reservations of one subscriber. Runs inside the caller's batch
  -- transaction (no commit here). Returns 0 when the subscriber is locked by someone else
  -- or has nothing left to expire.
  FUNCTION expire_subscriber(
    p_subscriber_id IN subscriber.subscriber_id%TYPE,
    p_now           IN TIMESTAMP
  ) RETURN PLS_INTEGER
  IS
    l_locked_id  subscriber.subscriber_id%TYPE;
    l_expired    t_expired_rows;
    l_ledger     t_ledger_rows := t_ledger_rows();
    l_released   t_units_by_bucket;
    l_bucket_id  VARCHAR2(40);
  BEGIN
    -- 1. Aggregate root first. SKIP LOCKED: never wait behind an in-flight CCR.
    BEGIN
      SELECT s.subscriber_id
        INTO l_locked_id
        FROM subscriber s
       WHERE s.subscriber_id = p_subscriber_id
         FOR UPDATE SKIP LOCKED;
    EXCEPTION
      WHEN NO_DATA_FOUND THEN
        RETURN 0;
    END;

    -- 2. Re-read the expired ACTIVE reservations now that the subscriber is locked; the
    --    application may have committed or released them since the candidate scan.
    SELECT r.reservation_id, r.session_id, r.rating_group
      BULK COLLECT INTO l_expired
      FROM reservation r
     WHERE r.subscriber_id = p_subscriber_id
       AND r.status = 'ACTIVE'
       AND r.expires_at < p_now
     ORDER BY r.reservation_id
       FOR UPDATE SKIP LOCKED;

    IF l_expired.COUNT = 0 THEN
      RETURN 0;
    END IF;

    -- 3. Allocations of exactly the reservations locked above (a subscriber has a handful
    --    of concurrent reservations, so this is a few PK range scans).
    FOR i IN 1 .. l_expired.COUNT LOOP
      FOR a IN (SELECT ra.bucket_id, ra.units, ra.service_units
                  FROM reservation_alloc ra
                 WHERE ra.reservation_id = l_expired(i).reservation_id)
      LOOP
        IF l_released.EXISTS(a.bucket_id) THEN
          l_released(a.bucket_id) := l_released(a.bucket_id) + a.units;
        ELSE
          l_released(a.bucket_id) := a.units;
        END IF;

        l_ledger.EXTEND;
        l_ledger(l_ledger.LAST).reservation_id := l_expired(i).reservation_id;
        l_ledger(l_ledger.LAST).session_id     := l_expired(i).session_id;
        l_ledger(l_ledger.LAST).rating_group   := l_expired(i).rating_group;
        l_ledger(l_ledger.LAST).bucket_id      := a.bucket_id;
        l_ledger(l_ledger.LAST).service_units  := a.service_units;
      END LOOP;
    END LOOP;

    -- 4. Return the units, one UPDATE per bucket, in bucket_id order. GREATEST keeps the
    --    sweep idempotent against a bucket that was already corrected by hand; the CHECK
    --    constraint would reject a negative value anyway.
    l_bucket_id := l_released.FIRST;
    WHILE l_bucket_id IS NOT NULL LOOP
      UPDATE balance_bucket b
         SET b.reserved = GREATEST(b.reserved - l_released(l_bucket_id), 0)
       WHERE b.subscriber_id = p_subscriber_id
         AND b.bucket_id = l_bucket_id;
      l_bucket_id := l_released.NEXT(l_bucket_id);
    END LOOP;

    -- 5. Close the reservations.
    FORALL i IN 1 .. l_expired.COUNT
      UPDATE reservation r
         SET r.status = 'EXPIRED'
       WHERE r.reservation_id = l_expired(i).reservation_id;

    -- 6. Audit trail: no money moves (delta 0), service_units records what was released.
    FORALL i IN 1 .. l_ledger.COUNT
      INSERT INTO ledger
        (subscriber_id, session_id, reservation_id, bucket_id, rating_group,
         delta, service_units, reason)
      VALUES
        (p_subscriber_id, l_ledger(i).session_id, l_ledger(i).reservation_id,
         l_ledger(i).bucket_id, l_ledger(i).rating_group,
         0, l_ledger(i).service_units, 'EXPIRY');

    -- 7. Invalidate any balance snapshot the application holds for this subscriber.
    UPDATE subscriber s
       SET s.version    = s.version + 1,
           s.updated_at = SYS_EXTRACT_UTC(SYSTIMESTAMP)
     WHERE s.subscriber_id = p_subscriber_id;

    RETURN l_expired.COUNT;
  END expire_subscriber;

  FUNCTION expire_reservations(p_batch_size IN PLS_INTEGER DEFAULT 500) RETURN PLS_INTEGER IS
    l_now          CONSTANT TIMESTAMP(6) := SYS_EXTRACT_UTC(SYSTIMESTAMP);
    l_subscribers  t_subscriber_ids;
    l_batch_count  PLS_INTEGER;
    l_total        PLS_INTEGER := 0;
    l_failures     PLS_INTEGER := 0;
    l_first_error  VARCHAR2(1000);
    l_prev_module  VARCHAR2(64);
    l_prev_action  VARCHAR2(64);
  BEGIN
    -- Read first: the exception handler restores these values on any error.
    DBMS_APPLICATION_INFO.READ_MODULE(l_prev_module, l_prev_action);

    IF p_batch_size IS NULL OR p_batch_size < 1 THEN
      RAISE_APPLICATION_ERROR(-20001, 'p_batch_size must be a positive integer');
    END IF;

    DBMS_APPLICATION_INFO.SET_MODULE(module_name => c_module, action_name => c_action_expire);

    -- l_now is fixed for the whole call, so the candidate set is finite: every batch that
    -- expires something shrinks it, and a batch without progress (only locked or failing
    -- subscribers left) ends the loop.
    LOOP
      -- Candidate scan: consistent read, no locks. Range scan on ix_reservation_status_exp
      -- with STOPKEY, oldest first; then one entry per subscriber, sorted for determinism.
      SELECT c.subscriber_id
        BULK COLLECT INTO l_subscribers
        FROM (SELECT r.subscriber_id
                FROM reservation r
               WHERE r.status = 'ACTIVE'
                 AND r.expires_at < l_now
               ORDER BY r.expires_at
               FETCH FIRST p_batch_size ROWS ONLY) c
       GROUP BY c.subscriber_id
       ORDER BY c.subscriber_id;

      l_batch_count := 0;
      FOR i IN 1 .. l_subscribers.COUNT LOOP
        -- One subscriber failing (corrupt data, constraint violation) must not block the
        -- expiry of everybody else: undo its partial work and continue.
        SAVEPOINT sp_subscriber;
        BEGIN
          l_batch_count := l_batch_count + expire_subscriber(l_subscribers(i), l_now);
        EXCEPTION
          WHEN OTHERS THEN
            ROLLBACK TO SAVEPOINT sp_subscriber;
            l_failures := l_failures + 1;
            IF l_first_error IS NULL THEN
              l_first_error := SUBSTR('subscriber ' || l_subscribers(i) || ': ' || SQLERRM, 1, 1000);
            END IF;
        END;
      END LOOP;

      COMMIT;
      l_total := l_total + l_batch_count;
      DBMS_APPLICATION_INFO.SET_CLIENT_INFO('expired=' || l_total || ' failures=' || l_failures);

      EXIT WHEN l_batch_count = 0;
    END LOOP;

    restore_module(l_prev_module, l_prev_action);

    IF l_failures > 0 THEN
      -- The successful batches are committed; make the failure visible to the caller and
      -- in USER_SCHEDULER_JOB_RUN_DETAILS instead of swallowing it.
      RAISE_APPLICATION_ERROR(
        c_err_partial_failure,
        SUBSTR(l_failures || ' subscriber attempt(s) failed, ' || l_total
               || ' reservation(s) expired; first error: ' || l_first_error, 1, 2000));
    END IF;

    RETURN l_total;
  EXCEPTION
    WHEN OTHERS THEN
      ROLLBACK;
      restore_module(l_prev_module, l_prev_action);
      RAISE;
  END expire_reservations;

  FUNCTION purge_closed_reservations(p_older_than_days IN PLS_INTEGER DEFAULT 7) RETURN PLS_INTEGER IS
    -- SKIP LOCKED rows are locked as they are fetched, so FETCH ... LIMIT locks exactly
    -- one batch. (FETCH FIRST n ROWS ONLY cannot be combined with FOR UPDATE: ORA-02014.)
    CURSOR c_closed(p_cutoff IN TIMESTAMP) IS
      SELECT r.reservation_id
        FROM reservation r
       WHERE r.status IN ('COMMITTED', 'RELEASED', 'EXPIRED')
         AND r.expires_at < p_cutoff
         FOR UPDATE SKIP LOCKED;

    l_cutoff       TIMESTAMP(6);
    l_ids          t_reservation_ids;
    l_total        PLS_INTEGER := 0;
    l_prev_module  VARCHAR2(64);
    l_prev_action  VARCHAR2(64);
  BEGIN
    DBMS_APPLICATION_INFO.READ_MODULE(l_prev_module, l_prev_action);

    IF p_older_than_days IS NULL OR p_older_than_days < 0 THEN
      RAISE_APPLICATION_ERROR(-20002, 'p_older_than_days must be zero or a positive integer');
    END IF;

    l_cutoff := SYS_EXTRACT_UTC(SYSTIMESTAMP) - NUMTODSINTERVAL(p_older_than_days, 'DAY');

    DBMS_APPLICATION_INFO.SET_MODULE(module_name => c_module, action_name => c_action_purge);

    LOOP
      -- Reopened per batch: a FOR UPDATE cursor cannot be fetched across a COMMIT
      -- (ORA-01002). Deleted rows are gone and locked rows are skipped, so the loop ends.
      OPEN c_closed(l_cutoff);
      FETCH c_closed BULK COLLECT INTO l_ids LIMIT c_purge_batch;
      CLOSE c_closed;

      EXIT WHEN l_ids.COUNT = 0;

      -- Children first (fk_resalloc_reservation has no ON DELETE CASCADE on purpose).
      FORALL i IN 1 .. l_ids.COUNT
        DELETE FROM reservation_alloc ra
         WHERE ra.reservation_id = l_ids(i);

      FORALL i IN 1 .. l_ids.COUNT
        DELETE FROM reservation r
         WHERE r.reservation_id = l_ids(i);

      l_total := l_total + SQL%ROWCOUNT;
      COMMIT;
      DBMS_APPLICATION_INFO.SET_CLIENT_INFO('purged=' || l_total);
    END LOOP;

    restore_module(l_prev_module, l_prev_action);
    RETURN l_total;
  EXCEPTION
    WHEN OTHERS THEN
      IF c_closed%ISOPEN THEN
        CLOSE c_closed;
      END IF;
      ROLLBACK;
      restore_module(l_prev_module, l_prev_action);
      RAISE;
  END purge_closed_reservations;

  PROCEDURE run_housekeeping IS
    l_expired PLS_INTEGER;
    l_purged  PLS_INTEGER;
  BEGIN
    l_expired := expire_reservations;
    l_purged  := purge_closed_reservations;
    DBMS_OUTPUT.PUT_LINE('abmf_pkg.run_housekeeping expired=' || l_expired
                         || ' purged=' || l_purged);
  END run_housekeeping;

END abmf_pkg;
/
