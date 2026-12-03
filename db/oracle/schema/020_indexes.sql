-- 020_indexes.sql - secondary indexes.
--
-- Every foreign key has an index whose leading columns are the FK columns. Without it a
-- DELETE or key UPDATE on the parent takes a TM share lock on the whole child table and
-- full-scans it, which on a busy OLTP schema shows up as "enq: TM - contention".
-- Already covered by primary keys (leading columns):
--   balance_bucket(subscriber_id)       -> pk_balance_bucket (subscriber_id, bucket_id)
--   reservation_alloc(reservation_id)   -> pk_reservation_alloc (reservation_id, bucket_id)
--
-- Each extra index is paid on every insert of the charging path, so the set is minimal:
-- only access paths used by the application, abmf_pkg or the reconciliation tooling.
--
-- reservation(subscriber_id, status): FK index for fk_reservation_subscriber, also used by
-- abmf_pkg to find the expired ACTIVE reservations of one subscriber under its row lock.
CREATE INDEX ix_reservation_sub_status ON reservation (subscriber_id, status)
INITRANS 4
/
-- reservation(status, expires_at): the expiry sweep
--   WHERE status = 'ACTIVE' AND expires_at < :now ORDER BY expires_at
-- is a single index range scan with STOPKEY and no sort; the purge of closed reservations
-- uses the same index (one range per closed status). COMPRESS 1 deduplicates the
-- low-cardinality leading column (basic prefix compression, no extra licence).
CREATE INDEX ix_reservation_status_exp ON reservation (status, expires_at)
COMPRESS 1
INITRANS 4
/
-- reservation(session_id): CCR-U/CCR-T and Nchf update/release look up the reservations
-- of a session; also the entry point when troubleshooting a single session.
CREATE INDEX ix_reservation_session ON reservation (session_id)
INITRANS 4
/
-- reservation_alloc(subscriber_id, bucket_id): FK index for fk_resalloc_bucket.
CREATE INDEX ix_resalloc_bucket ON reservation_alloc (subscriber_id, bucket_id)
INITRANS 4
/
-- Partition-aligned (LOCAL) indexes on ledger and cdr. A local index is dropped together
-- with its table partition, so retention never rebuilds or invalidates it. The block tries
-- LOCAL first and falls back to a regular index when Partitioning is not enabled
-- (ORA-00439) or when 010_tables.sql already fell back to a heap table (ORA-14016:
-- underlying table of a LOCAL partitioned index must be partitioned). Anything else is
-- re-raised.
DECLARE
  e_partitioning_unavailable EXCEPTION;
  PRAGMA EXCEPTION_INIT(e_partitioning_unavailable, -439);
  e_table_not_partitioned EXCEPTION;
  PRAGMA EXCEPTION_INIT(e_table_not_partitioned, -14016);

  PROCEDURE create_local_index(p_ddl IN VARCHAR2) IS
  BEGIN
    EXECUTE IMMEDIATE p_ddl || ' LOCAL';
  EXCEPTION
    WHEN e_partitioning_unavailable OR e_table_not_partitioned THEN
      EXECUTE IMMEDIATE p_ddl;
  END create_local_index;
BEGIN
  -- Statement of account / dispute handling: movements of one subscriber in a time range.
  create_local_index('CREATE INDEX ix_ledger_sub_created ON ledger (subscriber_id, created_at)');
  -- Reconciliation and troubleshooting by charging session (CDR x ledger).
  create_local_index('CREATE INDEX ix_ledger_session ON ledger (session_id)');
  -- Usage history of one subscriber (customer care, fraud analysis).
  create_local_index('CREATE INDEX ix_cdr_sub_created ON cdr (subscriber_id, created_at)');
  -- CDRs of a charging session (reconciliation against the ledger).
  create_local_index('CREATE INDEX ix_cdr_session ON cdr (session_id)');
END;
/
