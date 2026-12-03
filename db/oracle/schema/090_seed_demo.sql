-- 090_seed_demo.sql - demo subscribers (docs/architecture/interfaces.md, section 11).
-- Same data as config/subscribers.toml for the in-memory store.
--
-- Units: MONETARY buckets in micros (BRL 1.00 = 1000000); DATA in bytes, VOICE in
-- seconds, SMS in events. Allowances (priority 10) are consumed before the main wallet
-- (priority 100) and expire 30 days after seeding; the main wallet does not expire.
--
-- 5511990000001: full bundle (BRL 50.00, 1 GiB RG 100, 2 GiB social RG 101,
--                6000 s voice RG 300, 100 SMS RG 400)
INSERT INTO subscriber (subscriber_id, imsi, status, tariff_plan, version)
VALUES ('5511990000001', '001010000000001', 'ACTIVE', 'PRE-PAGO-LAB', 0)
/
INSERT INTO balance_bucket (subscriber_id, bucket_id, kind, rating_groups, amount, reserved, priority, expires_at)
VALUES ('5511990000001', 'main', 'MONETARY', NULL, 50000000, 0, 100, NULL)
/
INSERT INTO balance_bucket (subscriber_id, bucket_id, kind, rating_groups, amount, reserved, priority, expires_at)
VALUES ('5511990000001', 'data-30d', 'DATA', '100', 1073741824, 0, 10,
        SYS_EXTRACT_UTC(SYSTIMESTAMP) + INTERVAL '30' DAY)
/
INSERT INTO balance_bucket (subscriber_id, bucket_id, kind, rating_groups, amount, reserved, priority, expires_at)
VALUES ('5511990000001', 'social-30d', 'DATA', '101', 2147483648, 0, 10,
        SYS_EXTRACT_UTC(SYSTIMESTAMP) + INTERVAL '30' DAY)
/
INSERT INTO balance_bucket (subscriber_id, bucket_id, kind, rating_groups, amount, reserved, priority, expires_at)
VALUES ('5511990000001', 'voice-100min', 'VOICE', '300', 6000, 0, 10,
        SYS_EXTRACT_UTC(SYSTIMESTAMP) + INTERVAL '30' DAY)
/
INSERT INTO balance_bucket (subscriber_id, bucket_id, kind, rating_groups, amount, reserved, priority, expires_at)
VALUES ('5511990000001', 'sms-100', 'SMS', '400', 100, 0, 10,
        SYS_EXTRACT_UTC(SYSTIMESTAMP) + INTERVAL '30' DAY)
/
-- 5511990000002: BRL 0.50, runs out within the session (Final-Unit-Indication)
INSERT INTO subscriber (subscriber_id, imsi, status, tariff_plan, version)
VALUES ('5511990000002', '001010000000002', 'ACTIVE', 'PRE-PAGO-LAB', 0)
/
INSERT INTO balance_bucket (subscriber_id, bucket_id, kind, rating_groups, amount, reserved, priority, expires_at)
VALUES ('5511990000002', 'main', 'MONETARY', NULL, 500000, 0, 100, NULL)
/
-- 5511990000003: SUSPENDED with BRL 10.00 (DIAMETER_END_USER_SERVICE_DENIED, 4010)
INSERT INTO subscriber (subscriber_id, imsi, status, tariff_plan, version)
VALUES ('5511990000003', '001010000000003', 'SUSPENDED', 'PRE-PAGO-LAB', 0)
/
INSERT INTO balance_bucket (subscriber_id, bucket_id, kind, rating_groups, amount, reserved, priority, expires_at)
VALUES ('5511990000003', 'main', 'MONETARY', NULL, 10000000, 0, 100, NULL)
/
-- 5511990000004: ACTIVE with an empty wallet (DIAMETER_CREDIT_LIMIT_REACHED, 4012)
INSERT INTO subscriber (subscriber_id, imsi, status, tariff_plan, version)
VALUES ('5511990000004', '001010000000004', 'ACTIVE', 'PRE-PAGO-LAB', 0)
/
INSERT INTO balance_bucket (subscriber_id, bucket_id, kind, rating_groups, amount, reserved, priority, expires_at)
VALUES ('5511990000004', 'main', 'MONETARY', NULL, 0, 0, 100, NULL)
/
COMMIT
/
