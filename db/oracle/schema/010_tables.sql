-- 010_tables.sql - OCS account and balance management (ABMF) tables.
--
-- Contract: docs/architecture/interfaces.md, section 6.
-- File convention: every statement ends with a line containing only "/".
-- Plain SQL has no trailing semicolon; PL/SQL blocks keep their END;.
-- No blank lines inside plain SQL statements (SQL*Plus SQLBLANKLINES OFF).
--
-- Conventions used in this schema:
--   * All timestamps are TIMESTAMP(6) in UTC. DEFAULT ON NULL applies the default even
--     when the driver binds an explicit NULL (DEFAULT alone only covers omitted columns).
--   * Constraints are named (pk_/fk_/ck_/uq_) so violations are self-explanatory in logs
--     and so they can be disabled/validated by name during maintenance.
--   * INITRANS 4 on the hot OLTP tables reserves ITL slots up front, so concurrent
--     transactions touching different rows of the same block do not queue on
--     "enq: TX - allocate ITL entry" when free space in the block is short.
--   * ledger and cdr are append-only and carry no foreign keys on purpose: they are the
--     financial/audit record and must outlive the operational rows they reference
--     (reservations are purged after 7 days), and an FK probe per insert is pure cost
--     on the hottest insert path.
--
-- Aggregate root. Every balance change bumps version (optimistic concurrency):
--   UPDATE subscriber SET version = version + 1 WHERE subscriber_id = :id AND version = :v
-- Zero rows updated = concurrent change; the application retries the whole operation.
-- The same row is also the lock-ordering root: subscriber first, then its buckets.
CREATE TABLE subscriber (
  subscriber_id  VARCHAR2(20)  NOT NULL,
  imsi           VARCHAR2(15),
  status         VARCHAR2(12)  DEFAULT ON NULL 'ACTIVE',
  tariff_plan    VARCHAR2(40)  NOT NULL,
  version        NUMBER(19)    DEFAULT ON NULL 0,
  created_at     TIMESTAMP(6)  DEFAULT ON NULL SYS_EXTRACT_UTC(SYSTIMESTAMP),
  updated_at     TIMESTAMP(6)  DEFAULT ON NULL SYS_EXTRACT_UTC(SYSTIMESTAMP),
  CONSTRAINT pk_subscriber PRIMARY KEY (subscriber_id),
  CONSTRAINT uq_subscriber_imsi UNIQUE (imsi),
  CONSTRAINT ck_subscriber_status CHECK (status IN ('ACTIVE', 'SUSPENDED', 'TERMINATED')),
  CONSTRAINT ck_subscriber_msisdn CHECK (REGEXP_LIKE(subscriber_id, '^[0-9]{6,15}$')),
  CONSTRAINT ck_subscriber_imsi CHECK (REGEXP_LIKE(imsi, '^[0-9]{6,15}$')),
  CONSTRAINT ck_subscriber_version CHECK (version >= 0)
)
INITRANS 4
/
-- One row per balance bucket (monetary wallet or allowance). The CHECK constraint is the
-- last line of defence against negative or over-reserved balances: even a buggy code path
-- that skips the optimistic check cannot commit an impossible balance (ORA-02290).
-- rating_groups is a deliberately denormalised list ("100,101"; NULL = all rating groups):
-- the charging path always reads all buckets of one subscriber in a single PK range scan
-- and matches rating groups in memory, so a child table would only add a join.
CREATE TABLE balance_bucket (
  subscriber_id  VARCHAR2(20)  NOT NULL,
  bucket_id      VARCHAR2(40)  NOT NULL,
  kind           VARCHAR2(10)  NOT NULL,
  rating_groups  VARCHAR2(200),
  amount         NUMBER(20)    NOT NULL,
  reserved       NUMBER(20)    DEFAULT ON NULL 0,
  priority       NUMBER(5)     DEFAULT ON NULL 100,
  expires_at     TIMESTAMP(6),
  CONSTRAINT pk_balance_bucket PRIMARY KEY (subscriber_id, bucket_id),
  CONSTRAINT fk_bucket_subscriber FOREIGN KEY (subscriber_id)
    REFERENCES subscriber (subscriber_id),
  CONSTRAINT ck_bucket_kind CHECK (kind IN ('MONETARY', 'DATA', 'VOICE', 'SMS')),
  CONSTRAINT ck_bucket_balance CHECK (amount >= 0 AND reserved >= 0 AND reserved <= amount),
  CONSTRAINT ck_bucket_priority CHECK (priority >= 0),
  CONSTRAINT ck_bucket_rating_groups CHECK (
    REGEXP_LIKE(rating_groups, '^ *[0-9]+( *, *[0-9]+)* *$'))
)
INITRANS 4
/
-- Credit reservations (Gy/Ro Granted-Service-Unit, Nchf quota). ACTIVE rows hold units in
-- balance_bucket.reserved until committed (usage reported), released (session end) or
-- expired by abmf_pkg.expire_reservations (the node that owned the session died).
CREATE TABLE reservation (
  reservation_id  VARCHAR2(64)   NOT NULL,
  subscriber_id   VARCHAR2(20)   NOT NULL,
  session_id      VARCHAR2(255)  NOT NULL,
  rating_group    NUMBER(10),
  unit            VARCHAR2(10)   NOT NULL,
  granted         NUMBER(20)     NOT NULL,
  created_at      TIMESTAMP(6)   DEFAULT ON NULL SYS_EXTRACT_UTC(SYSTIMESTAMP),
  expires_at      TIMESTAMP(6)   NOT NULL,
  status          VARCHAR2(10)   DEFAULT ON NULL 'ACTIVE',
  CONSTRAINT pk_reservation PRIMARY KEY (reservation_id),
  CONSTRAINT fk_reservation_subscriber FOREIGN KEY (subscriber_id)
    REFERENCES subscriber (subscriber_id),
  CONSTRAINT ck_reservation_status CHECK (
    status IN ('ACTIVE', 'COMMITTED', 'RELEASED', 'EXPIRED')),
  CONSTRAINT ck_reservation_granted CHECK (granted >= 0)
)
INITRANS 4
/
-- How a reservation was funded: units taken from each bucket (micros for MONETARY,
-- service units otherwise) and the service units they cover. The FK to balance_bucket
-- guarantees a reservation never points at a bucket that does not exist.
CREATE TABLE reservation_alloc (
  reservation_id  VARCHAR2(64)  NOT NULL,
  bucket_id       VARCHAR2(40)  NOT NULL,
  subscriber_id   VARCHAR2(20)  NOT NULL,
  units           NUMBER(20)    NOT NULL,
  service_units   NUMBER(20)    NOT NULL,
  CONSTRAINT pk_reservation_alloc PRIMARY KEY (reservation_id, bucket_id),
  CONSTRAINT fk_resalloc_reservation FOREIGN KEY (reservation_id)
    REFERENCES reservation (reservation_id),
  CONSTRAINT fk_resalloc_bucket FOREIGN KEY (subscriber_id, bucket_id)
    REFERENCES balance_bucket (subscriber_id, bucket_id),
  CONSTRAINT ck_resalloc_units CHECK (units >= 0 AND service_units >= 0)
)
INITRANS 4
/
-- Balance ledger: one row per balance movement (append-only). Interval-partitioned by
-- month on created_at; falls back to a heap table when Partitioning is not enabled
-- (ORA-00439). Any other error is re-raised.
-- ledger_id is an identity with a large cache: inserts never serialise on the sequence.
-- The primary key is enforced by a global index (ledger_id alone is not partition-aligned);
-- a rare ledger purge therefore uses DROP PARTITION ... UPDATE INDEXES, which since 12c
-- is a metadata operation with asynchronous global index maintenance.
DECLARE
  e_partitioning_unavailable EXCEPTION;
  PRAGMA EXCEPTION_INIT(e_partitioning_unavailable, -439);
  c_table CONSTANT VARCHAR2(4000) := q'[
CREATE TABLE ledger (
  ledger_id       NUMBER GENERATED BY DEFAULT AS IDENTITY (CACHE 1000),
  subscriber_id   VARCHAR2(20)   NOT NULL,
  session_id      VARCHAR2(255),
  reservation_id  VARCHAR2(64),
  bucket_id       VARCHAR2(40),
  rating_group    NUMBER(10),
  delta           NUMBER(20)     NOT NULL,
  service_units   NUMBER(20),
  reason          VARCHAR2(12)   NOT NULL,
  created_at      TIMESTAMP(6)   DEFAULT ON NULL SYS_EXTRACT_UTC(SYSTIMESTAMP),
  CONSTRAINT pk_ledger PRIMARY KEY (ledger_id),
  CONSTRAINT ck_ledger_reason CHECK (reason IN ('DEBIT', 'REFUND', 'TOPUP', 'EXPIRY'))
)]';
  c_partitioning CONSTANT VARCHAR2(400) := q'[
PARTITION BY RANGE (created_at)
INTERVAL (NUMTOYMINTERVAL(1, 'MONTH'))
(PARTITION p_initial VALUES LESS THAN (TIMESTAMP '2026-01-01 00:00:00'))]';
BEGIN
  EXECUTE IMMEDIATE c_table || c_partitioning;
EXCEPTION
  WHEN e_partitioning_unavailable THEN
    EXECUTE IMMEDIATE c_table;
END;
/
-- Charging data records (one per closed session/container). Interval-partitioned by day
-- on created_at so retention is DROP PARTITION (metadata, almost no redo/undo) instead of
-- a DELETE that would generate redo for every row and fight the charging workload.
-- cdr_id is supplied by the application and is the idempotency key, so the primary key
-- must be on cdr_id alone (global index); see db/oracle/README.md for the purge recipe.
DECLARE
  e_partitioning_unavailable EXCEPTION;
  PRAGMA EXCEPTION_INIT(e_partitioning_unavailable, -439);
  c_table CONSTANT VARCHAR2(4000) := q'[
CREATE TABLE cdr (
  cdr_id          VARCHAR2(64)   NOT NULL,
  session_id      VARCHAR2(255)  NOT NULL,
  subscriber_id   VARCHAR2(20)   NOT NULL,
  node            VARCHAR2(255),
  service         VARCHAR2(20),
  rating_group    NUMBER(10),
  unit            VARCHAR2(10),
  units_used      NUMBER(20),
  charged_micros  NUMBER(20),
  zone            VARCHAR2(32),
  cause           VARCHAR2(64),
  opened_at       TIMESTAMP(6),
  closed_at       TIMESTAMP(6),
  created_at      TIMESTAMP(6)   DEFAULT ON NULL SYS_EXTRACT_UTC(SYSTIMESTAMP),
  CONSTRAINT pk_cdr PRIMARY KEY (cdr_id),
  CONSTRAINT ck_cdr_amounts CHECK (units_used >= 0 AND charged_micros >= 0)
)]';
  c_partitioning CONSTANT VARCHAR2(400) := q'[
PARTITION BY RANGE (created_at)
INTERVAL (NUMTODSINTERVAL(1, 'DAY'))
(PARTITION p_initial VALUES LESS THAN (TIMESTAMP '2026-01-01 00:00:00'))]';
BEGIN
  EXECUTE IMMEDIATE c_table || c_partitioning;
EXCEPTION
  WHEN e_partitioning_unavailable THEN
    EXECUTE IMMEDIATE c_table;
END;
/
COMMENT ON TABLE subscriber IS 'Account aggregate root; version drives optimistic concurrency and lock ordering starts here'
/
COMMENT ON COLUMN subscriber.subscriber_id IS 'MSISDN in E.164 without the leading plus sign'
/
COMMENT ON COLUMN subscriber.version IS 'Incremented by every balance change, including abmf_pkg.expire_reservations'
/
COMMENT ON TABLE balance_bucket IS 'Monetary wallet (micros, BRL 1 = 1000000) or allowance (bytes, seconds, events)'
/
COMMENT ON COLUMN balance_bucket.rating_groups IS 'Comma separated rating groups this bucket can fund; NULL means all'
/
COMMENT ON COLUMN balance_bucket.priority IS 'Consumption order, lower first (allowances 10, main wallet 100)'
/
COMMENT ON COLUMN balance_bucket.reserved IS 'Units held by ACTIVE reservations; never above amount (ck_bucket_balance)'
/
COMMENT ON TABLE reservation IS 'Credit reservations; ACTIVE rows past expires_at are released by abmf_pkg'
/
COMMENT ON TABLE reservation_alloc IS 'Per-bucket funding of a reservation'
/
COMMENT ON COLUMN reservation_alloc.units IS 'Units held in the bucket (micros for MONETARY buckets)'
/
COMMENT ON COLUMN reservation_alloc.service_units IS 'Service units (bytes, seconds, events) covered by this allocation'
/
COMMENT ON TABLE ledger IS 'Append-only balance ledger, monthly interval partitions, no foreign keys by design'
/
COMMENT ON TABLE cdr IS 'Charging data records, daily interval partitions, retention by DROP PARTITION'
/
