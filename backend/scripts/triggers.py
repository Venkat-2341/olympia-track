"""Generate tamper-detection triggers for each node type.

A trigger fires on every INSERT/UPDATE/DELETE. Writes coming from the API
carry ``SET @api_context = <API_CONTEXT_SECRET>``; anything else (a DBA in a
SQL console, a rogue script) is logged.

* Primary node: logs to ``olympia_auth.direct_modification_log`` **and**
  appends a hash-chained ``UNAUTHORIZED`` entry to ``audit_log`` using the
  same ``audit_chain_head`` lock as the API, so the chain stays verifiable.
* Shard nodes: the auth DB is on another server, so they log to a local
  ``direct_modification_log`` that the API aggregates across shards.
"""

from __future__ import annotations

META_TABLES = [
    ("Sport", "NEW.SportID", "OLD.SportID"),
    ("Venue", "NEW.VenueID", "OLD.VenueID"),
    ("Tournament", "NEW.TournamentID", "OLD.TournamentID"),
    ("Team", "NEW.TeamID", "OLD.TeamID"),
    ("Event", "NEW.EventID", "OLD.EventID"),
    ("Participation", "NEW.ParticipationID", "OLD.ParticipationID"),
    ("Equipment", "NEW.EquipmentID", "OLD.EquipmentID"),
    ("PracticeSession", "NEW.SessionID", "OLD.SessionID"),
    ("TournamentRegistration", "NEW.RegID", "OLD.RegID"),
    ("member_directory", "NEW.member_id", "OLD.member_id"),
    ("performance_log_locator", "NEW.log_id", "OLD.log_id"),
    ("medical_record_locator", "NEW.record_id", "OLD.record_id"),
    ("equipment_issue_locator", "NEW.issue_id", "OLD.issue_id"),
    ("id_counters", "NEW.entity_name", "OLD.entity_name"),
    ("shard_map", "NEW.bucket_id", "OLD.bucket_id"),
]

SHARD_TABLES = [
    ("Member", "NEW.MemberID", "OLD.MemberID"),
    ("TeamMember", "CONCAT(NEW.TeamID, ',', NEW.MemberID)", "CONCAT(OLD.TeamID, ',', OLD.MemberID)"),
    ("PerformanceLog", "NEW.LogID", "OLD.LogID"),
    ("MedicalRecord", "NEW.RecordID", "OLD.RecordID"),
    ("EquipmentIssue", "NEW.IssueID", "OLD.IssueID"),
]

OPS = [("INSERT", "BEFORE INSERT", 0), ("UPDATE", "BEFORE UPDATE", 1), ("DELETE", "BEFORE DELETE", 1)]


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "''")


def primary_triggers(secret: str, meta_db: str = "olympia_track", auth_db: str = "olympia_auth") -> list[str]:
    statements = []
    s = _escape(secret)
    for table, new_pk, old_pk in META_TABLES:
        for op, timing, use_old in OPS:
            pk = old_pk if use_old else new_pk
            name = f"{table}_direct_{op.lower()}"
            statements.append(f"DROP TRIGGER IF EXISTS `{meta_db}`.`{name}`")
            statements.append(f"""
CREATE TRIGGER `{meta_db}`.`{name}` {timing} ON `{meta_db}`.`{table}`
FOR EACH ROW
BEGIN
    DECLARE _prev_hash VARCHAR(64);
    DECLARE _ts VARCHAR(23);
    DECLARE _details TEXT;
    DECLARE _record_id VARCHAR(255);
    DECLARE _entry_hash VARCHAR(64);
    IF @api_context IS NULL OR @api_context <> '{s}' THEN
        SET _record_id = CAST({pk} AS CHAR);
        SET _details = CONCAT('{{"source":"direct_db","db_name":"{meta_db}","db_user":"', CURRENT_USER(), '"}}');
        INSERT INTO {auth_db}.direct_modification_log (db_user, table_name, operation, row_key, details)
        VALUES (CURRENT_USER(), '{meta_db}.{table}', '{op}', _record_id, '{op} detected without API context');
        SELECT last_hash INTO _prev_hash FROM {auth_db}.audit_chain_head WHERE id = 1 FOR UPDATE;
        IF _prev_hash IS NULL THEN SET _prev_hash = REPEAT('0', 64); END IF;
        SET _ts = LEFT(DATE_FORMAT(UTC_TIMESTAMP(3), '%Y-%m-%d %H:%i:%s.%f'), 23);
        SET _entry_hash = SHA2(CONCAT(_ts, '|', '', '|', 'DIRECT_DB_ACCESS', '|', '{op}', '|',
            '{meta_db}.{table}', '|', _record_id, '|', 'UNAUTHORIZED', '|', _details, '|', '', '|', _prev_hash), 256);
        INSERT INTO {auth_db}.audit_log (timestamp, user_id, username, action, table_name, record_id,
            status, details, ip_address, prev_hash, entry_hash)
        VALUES (_ts, NULL, 'DIRECT_DB_ACCESS', '{op}', '{meta_db}.{table}', _record_id,
            'UNAUTHORIZED', _details, NULL, _prev_hash, _entry_hash);
        UPDATE {auth_db}.audit_chain_head SET last_hash = _entry_hash WHERE id = 1;
    END IF;
END""")
    return statements


def shard_triggers(secret: str, shard_db: str) -> list[str]:
    statements = []
    s = _escape(secret)
    for table, new_pk, old_pk in SHARD_TABLES:
        for op, timing, use_old in OPS:
            pk = old_pk if use_old else new_pk
            name = f"{table}_direct_{op.lower()}"
            statements.append(f"DROP TRIGGER IF EXISTS `{shard_db}`.`{name}`")
            statements.append(f"""
CREATE TRIGGER `{shard_db}`.`{name}` {timing} ON `{shard_db}`.`{table}`
FOR EACH ROW
BEGIN
    IF @api_context IS NULL OR @api_context <> '{s}' THEN
        INSERT INTO `{shard_db}`.direct_modification_log (db_user, table_name, operation, row_key, details)
        VALUES (CURRENT_USER(), '{shard_db}.{table}', '{op}', CAST({pk} AS CHAR),
                CONCAT('{{"source":"direct_db","node":"', @@hostname, '"}}'));
    END IF;
END""")
    return statements
