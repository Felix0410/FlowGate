-- 显式升级，先执行 V12 迁移。已有额度保留原扣减模式和原值。
DROP PROCEDURE IF EXISTS fg_v13_add_balance_fields;
DELIMITER //
CREATE PROCEDURE fg_v13_add_balance_fields()
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema=DATABASE() AND table_name='fg_api_quota_balance' AND column_name='metering_mode') THEN
        ALTER TABLE fg_api_quota_balance
            ADD metering_mode VARCHAR(20) NOT NULL DEFAULT 'SYNC_DB',
            ADD quota_epoch BIGINT NOT NULL DEFAULT 0,
            ADD metering_status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
            ADD CONSTRAINT ck_v13_balance_mode CHECK (
                quota_epoch >= 0 AND metering_mode IN ('SYNC_DB','REDIS_V13')
                AND metering_status IN ('ACTIVE','MIGRATING','FROZEN')
                AND (metering_mode <> 'REDIS_V13' OR quota_epoch > 0));
    END IF;
END //
DELIMITER ;
CALL fg_v13_add_balance_fields();
DROP PROCEDURE fg_v13_add_balance_fields;

CREATE TABLE IF NOT EXISTS fg_api_quota_reservation (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    balance_id BIGINT NOT NULL,
    application_id BIGINT NOT NULL,
    api_id BIGINT NOT NULL,
    period_yyyymm CHAR(6) NOT NULL,
    epoch BIGINT NOT NULL,
    issued_units BIGINT NOT NULL DEFAULT 0,
    settled_units BIGINT NOT NULL DEFAULT 0,
    returned_units BIGINT NOT NULL DEFAULT 0,
    settled_seq BIGINT NOT NULL DEFAULT 0,
    final_seq BIGINT NULL,
    allocation_version BIGINT NOT NULL DEFAULT 0,
    status VARCHAR(20) NOT NULL DEFAULT 'INITIALIZING',
    runtime_generation BIGINT NOT NULL,
    relay_owner VARCHAR(100) NULL,
    relay_lease_until DATETIME(3) NULL,
    relay_fence BIGINT NOT NULL DEFAULT 0,
    next_due_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
    FOREIGN KEY (balance_id) REFERENCES fg_api_quota_balance(id),
    FOREIGN KEY (application_id) REFERENCES fg_application(id),
    FOREIGN KEY (api_id) REFERENCES fg_api(id),
    UNIQUE KEY uq_v13_balance_epoch (balance_id,epoch),
    KEY ix_v13_reservation_due (status,next_due_at,id),
    KEY ix_v13_reservation_pool (application_id,api_id,period_yyyymm),
    CONSTRAINT ck_v13_reservation_accounting CHECK (
        epoch > 0 AND runtime_generation > 0 AND issued_units >= 0 AND settled_units >= 0
        AND returned_units >= 0 AND settled_units <= issued_units - returned_units
        AND settled_seq >= 0 AND (final_seq IS NULL OR final_seq >= settled_seq)
        AND allocation_version >= 0 AND relay_fence >= 0
        AND (status <> 'CLOSED' OR (final_seq IS NOT NULL AND final_seq = settled_seq
            AND settled_units = issued_units - returned_units))),
    CONSTRAINT ck_v13_reservation_status CHECK (
        status IN ('INITIALIZING','ACTIVE','DRAINING','FROZEN','CLOSED'))
) ENGINE=InnoDB;

DROP PROCEDURE IF EXISTS fg_v13_add_ledger_fields;
DELIMITER //
CREATE PROCEDURE fg_v13_add_ledger_fields()
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema=DATABASE() AND table_name='fg_api_quota_ledger' AND column_name='metering_source') THEN
        ALTER TABLE fg_api_quota_ledger
            ADD reservation_id BIGINT NULL,
            ADD quota_epoch BIGINT NULL,
            ADD event_seq BIGINT NULL,
            ADD authorized_at DATETIME(3) NULL,
            ADD settled_at DATETIME(3) NULL,
            ADD metering_source VARCHAR(20) NOT NULL DEFAULT 'SYNC_DB',
            ADD event_hash CHAR(64) NULL,
            ADD reserved_remaining_after BIGINT NULL,
            ADD UNIQUE KEY uq_v13_ledger_sequence (reservation_id,event_seq),
            ADD CONSTRAINT fk_v13_ledger_reservation FOREIGN KEY (reservation_id) REFERENCES fg_api_quota_reservation(id),
            ADD CONSTRAINT ck_v13_ledger_source CHECK (
                (metering_source='SYNC_DB' AND reservation_id IS NULL AND event_seq IS NULL)
                OR (metering_source='REDIS_V13' AND reservation_id IS NOT NULL AND event_seq IS NOT NULL
                    AND event_seq > 0 AND quota_epoch IS NOT NULL AND quota_epoch > 0
                    AND authorized_at IS NOT NULL AND settled_at IS NOT NULL AND event_hash IS NOT NULL
                    AND reserved_remaining_after IS NOT NULL AND reserved_remaining_after >= 0));
    END IF;
END //
DELIMITER ;
CALL fg_v13_add_ledger_fields();
DROP PROCEDURE fg_v13_add_ledger_fields;

CREATE TABLE IF NOT EXISTS fg_quota_mutation (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    mutation_id CHAR(36) NOT NULL UNIQUE,
    target_type VARCHAR(24) NOT NULL,
    target_id BIGINT NOT NULL,
    operation VARCHAR(32) NOT NULL,
    expected_version BIGINT NOT NULL,
    new_version BIGINT NOT NULL,
    status VARCHAR(20) NOT NULL,
    payload_hash CHAR(64) NOT NULL,
    error_code VARCHAR(64) NULL,
    next_due_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
    KEY ix_v13_mutation_due (status,next_due_at,id),
    CHECK (expected_version >= 0 AND new_version > expected_version),
    CHECK (status IN ('PENDING','FENCED','DB_COMMITTED','COMPLETE','FAILED'))
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS fg_quota_reconcile_record (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    reservation_id BIGINT NOT NULL,
    runtime_generation BIGINT NOT NULL,
    epoch BIGINT NOT NULL,
    db_seq BIGINT NOT NULL,
    redis_seq BIGINT NULL,
    difference_code VARCHAR(64) NOT NULL,
    status VARCHAR(20) NOT NULL,
    snapshot_json JSON NOT NULL,
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    resolved_at DATETIME(3) NULL,
    operator_id BIGINT NULL,
    FOREIGN KEY (reservation_id) REFERENCES fg_api_quota_reservation(id),
    FOREIGN KEY (operator_id) REFERENCES fg_principal(id),
    KEY ix_v13_reconcile_status (status,id),
    KEY ix_v13_reconcile_reservation (reservation_id,id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS fg_quota_recovery_state (
    id TINYINT NOT NULL PRIMARY KEY,
    runtime_generation BIGINT NOT NULL DEFAULT 0,
    status VARCHAR(20) NOT NULL DEFAULT 'CLOSED',
    approved_redis_run_id CHAR(40) NULL,
    operation_id CHAR(36) NULL,
    version BIGINT NOT NULL DEFAULT 0,
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
    CHECK (id=1 AND runtime_generation >= 0 AND version >= 0),
    CHECK (status IN ('CLOSED','RECOVERING','READY')),
    CHECK (status <> 'READY' OR (runtime_generation > 0 AND approved_redis_run_id IS NOT NULL))
) ENGINE=InnoDB;
INSERT INTO fg_quota_recovery_state(id) VALUES(1) ON DUPLICATE KEY UPDATE id=1;
