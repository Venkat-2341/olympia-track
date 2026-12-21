#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
from collections import defaultdict

import mysql.connector


def load_env_file(path: str) -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


load_env_file(os.path.join(os.path.dirname(__file__), "..", "..", ".env"))
load_env_file(os.path.join(os.path.dirname(__file__), "..", "..", ".env.example"))


DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", "3306")),
    "user": os.getenv("DB_USER", "root"),
    "password": os.getenv("DB_PASSWORD", ""),
}

META_DB = os.getenv("TRACK_META_DB", "olympia_track")
LEGACY_DB = os.getenv("TRACK_LEGACY_DB", "olympia_track_legacy")
SHARD_DBS = [
    part.strip()
    for part in os.getenv(
        "TRACK_SHARD_DBS",
        "olympia_track_shard_0,olympia_track_shard_1,olympia_track_shard_2",
    ).split(",")
    if part.strip()
]
SHARD_PORTS = [
    int(part.strip())
    for part in os.getenv(
        "SHARD_PORTS",
        ",".join([str(DB_CONFIG["port"])] * max(len(SHARD_DBS), 3)),
    ).split(",")
    if part.strip()
]
MULTI_INSTANCE_SAME_DB_TOPOLOGY = len(set(SHARD_DBS)) == 1 and len(set(SHARD_PORTS)) == len(SHARD_DBS)

SHARDED_TABLES = {
    "Member": {
        "id_col": "MemberID",
        "create": """
            CREATE TABLE IF NOT EXISTS Member (
                MemberID      INT PRIMARY KEY,
                Name          VARCHAR(100) NOT NULL,
                Image         VARCHAR(255),
                Age           INT NOT NULL CHECK (Age > 0),
                Email         VARCHAR(100) NOT NULL UNIQUE,
                ContactNumber VARCHAR(20) NOT NULL,
                Gender        ENUM('M','F','O') NOT NULL,
                Role          ENUM('Player','Coach','Admin') NOT NULL,
                JoinDate      DATE NOT NULL
            )
        """,
    },
    "TeamMember": {
        "id_col": None,
        "create": """
            CREATE TABLE IF NOT EXISTS TeamMember (
                TeamID    INT NOT NULL,
                MemberID  INT NOT NULL,
                JoinDate  DATE NOT NULL,
                Position  VARCHAR(30),
                IsCaptain BOOLEAN DEFAULT FALSE,
                PRIMARY KEY (TeamID, MemberID)
            )
        """,
    },
    "PerformanceLog": {
        "id_col": "LogID",
        "create": """
            CREATE TABLE IF NOT EXISTS PerformanceLog (
                LogID       INT PRIMARY KEY,
                MemberID    INT NOT NULL,
                SportID     INT NOT NULL,
                MetricName  VARCHAR(50) NOT NULL,
                MetricValue DECIMAL(10,2) NOT NULL,
                RecordDate  DATE NOT NULL
            )
        """,
    },
    "MedicalRecord": {
        "id_col": "RecordID",
        "create": """
            CREATE TABLE IF NOT EXISTS MedicalRecord (
                RecordID         INT PRIMARY KEY,
                MemberID         INT NOT NULL,
                MedicalCondition VARCHAR(100) NOT NULL,
                DiagnosisDate    DATE NOT NULL,
                RecoveryDate     DATE,
                Status           ENUM('Active','Recovered','Chronic') NOT NULL,
                CHECK (RecoveryDate IS NULL OR RecoveryDate >= DiagnosisDate)
            )
        """,
    },
    "EquipmentIssue": {
        "id_col": "IssueID",
        "create": """
            CREATE TABLE IF NOT EXISTS EquipmentIssue (
                IssueID     INT PRIMARY KEY,
                EquipmentID INT NOT NULL,
                MemberID    INT NOT NULL,
                IssueDate   DATE NOT NULL,
                ReturnDate  DATE,
                Quantity    INT NOT NULL CHECK (Quantity > 0),
                CHECK (ReturnDate IS NULL OR ReturnDate >= IssueDate)
            )
        """,
    },
}

METADATA_DDL = [
    """
    CREATE TABLE IF NOT EXISTS member_directory (
        member_id INT PRIMARY KEY,
        shard_id  INT NOT NULL,
        name      VARCHAR(100) NOT NULL,
        role      ENUM('Player','Coach','Admin') NOT NULL,
        email     VARCHAR(100) NOT NULL UNIQUE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS performance_log_locator (
        log_id    INT PRIMARY KEY,
        member_id INT NOT NULL,
        shard_id  INT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS medical_record_locator (
        record_id INT PRIMARY KEY,
        member_id INT NOT NULL,
        shard_id  INT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS equipment_issue_locator (
        issue_id  INT PRIMARY KEY,
        member_id INT NOT NULL,
        shard_id  INT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS id_counters (
        entity_name VARCHAR(50) PRIMARY KEY,
        next_id     INT NOT NULL CHECK (next_id >= 1)
    )
    """,
]

LOCATOR_TABLES = {
    "PerformanceLog": ("performance_log_locator", "log_id"),
    "MedicalRecord": ("medical_record_locator", "record_id"),
    "EquipmentIssue": ("equipment_issue_locator", "issue_id"),
}


def connect(database: str | None = None):
    params = dict(DB_CONFIG)
    if database:
        params["database"] = database
    return mysql.connector.connect(**params)


def shard_id_for(member_id: int) -> int:
    return member_id % len(SHARD_DBS)


def fq(db: str, table: str) -> str:
    return f"`{db}`.`{table}`"


def ensure_databases(include_legacy: bool = False) -> None:
    conn = connect()
    cur = conn.cursor()
    try:
        if include_legacy:
            cur.execute(f"CREATE DATABASE IF NOT EXISTS `{LEGACY_DB}`")
        for shard_db in SHARD_DBS:
            cur.execute(f"CREATE DATABASE IF NOT EXISTS `{shard_db}`")
        conn.commit()
    finally:
        cur.close()
        conn.close()


def ensure_metadata_tables() -> None:
    conn = connect(META_DB)
    cur = conn.cursor()
    try:
        for ddl in METADATA_DDL:
            cur.execute(ddl)
        conn.commit()
    finally:
        cur.close()
        conn.close()


def ensure_shard_tables() -> None:
    for shard_db in SHARD_DBS:
        conn = connect(shard_db)
        cur = conn.cursor()
        try:
            for spec in SHARDED_TABLES.values():
                cur.execute(spec["create"])
            conn.commit()
        finally:
            cur.close()
            conn.close()


def assert_source_tables_exist() -> None:
    conn = connect(META_DB)
    cur = conn.cursor(dictionary=True)
    try:
        for table in SHARDED_TABLES:
            cur.execute(
                """
                SELECT COUNT(*) AS c
                FROM information_schema.tables
                WHERE table_schema = %s AND table_name = %s
                """,
                (META_DB, table),
            )
            if cur.fetchone()["c"] != 1:
                raise RuntimeError(f"Missing source table {META_DB}.{table}")
    finally:
        cur.close()
        conn.close()


def reset_targets() -> None:
    meta_conn = connect(META_DB)
    meta_cur = meta_conn.cursor()
    try:
        for table in (
            "equipment_issue_locator",
            "medical_record_locator",
            "performance_log_locator",
            "member_directory",
        ):
            meta_cur.execute(f"DELETE FROM {table}")
        meta_cur.execute("DELETE FROM id_counters")
        meta_conn.commit()
    finally:
        meta_cur.close()
        meta_conn.close()

    for shard_db in SHARD_DBS:
        conn = connect(shard_db)
        cur = conn.cursor()
        try:
            for table in ("EquipmentIssue", "MedicalRecord", "PerformanceLog", "TeamMember", "Member"):
                cur.execute(f"DELETE FROM {table}")
            conn.commit()
        finally:
            cur.close()
            conn.close()


def _fetch_source_rows(table: str) -> list[dict]:
    conn = connect(META_DB)
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(f"SELECT * FROM {table}")
        return cur.fetchall()
    finally:
        cur.close()
        conn.close()


def migrate_data() -> dict[str, dict[int, int]]:
    source_members = _fetch_source_rows("Member")
    source_team_members = _fetch_source_rows("TeamMember")
    source_performance = _fetch_source_rows("PerformanceLog")
    source_medical = _fetch_source_rows("MedicalRecord")
    source_issues = _fetch_source_rows("EquipmentIssue")

    per_table_counts: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    shard_conns = {idx: connect(db_name) for idx, db_name in enumerate(SHARD_DBS)}
    shard_cursors = {idx: conn.cursor(dictionary=True) for idx, conn in shard_conns.items()}
    meta_conn = connect(META_DB)
    meta_cur = meta_conn.cursor(dictionary=True)
    try:
        for row in source_members:
            shard_id = shard_id_for(row["MemberID"])
            shard_cursors[shard_id].execute(
                """
                INSERT INTO Member
                    (MemberID, Name, Image, Age, Email, ContactNumber, Gender, Role, JoinDate)
                VALUES (%(MemberID)s, %(Name)s, %(Image)s, %(Age)s, %(Email)s, %(ContactNumber)s,
                        %(Gender)s, %(Role)s, %(JoinDate)s)
                """,
                row,
            )
            meta_cur.execute(
                """
                INSERT INTO member_directory (member_id, shard_id, name, role, email)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (row["MemberID"], shard_id, row["Name"], row["Role"], row["Email"]),
            )
            per_table_counts["Member"][shard_id] += 1

        for row in source_team_members:
            shard_id = shard_id_for(row["MemberID"])
            shard_cursors[shard_id].execute(
                """
                INSERT INTO TeamMember (TeamID, MemberID, JoinDate, Position, IsCaptain)
                VALUES (%(TeamID)s, %(MemberID)s, %(JoinDate)s, %(Position)s, %(IsCaptain)s)
                """,
                row,
            )
            per_table_counts["TeamMember"][shard_id] += 1

        for table_name, rows in (
            ("PerformanceLog", source_performance),
            ("MedicalRecord", source_medical),
            ("EquipmentIssue", source_issues),
        ):
            locator_table, locator_id_column = LOCATOR_TABLES[table_name]
            columns = list(rows[0].keys()) if rows else []
            insert_sql = (
                f"INSERT INTO {table_name} ({', '.join(columns)}) "
                f"VALUES ({', '.join(['%(' + column + ')s' for column in columns])})"
            )
            for row in rows:
                shard_id = shard_id_for(row["MemberID"])
                shard_cursors[shard_id].execute(insert_sql, row)
                meta_cur.execute(
                    f"INSERT INTO {locator_table} ({locator_id_column}, member_id, shard_id) VALUES (%s, %s, %s)",
                    (row[columns[0]], row["MemberID"], shard_id),
                )
                per_table_counts[table_name][shard_id] += 1

        id_values = {
            "MemberID": max((row["MemberID"] for row in source_members), default=0) + 1,
            "LogID": max((row["LogID"] for row in source_performance), default=0) + 1,
            "RecordID": max((row["RecordID"] for row in source_medical), default=0) + 1,
            "IssueID": max((row["IssueID"] for row in source_issues), default=0) + 1,
        }
        for entity_name, next_id in id_values.items():
            meta_cur.execute(
                "INSERT INTO id_counters (entity_name, next_id) VALUES (%s, %s)",
                (entity_name, next_id),
            )

        for conn in shard_conns.values():
            conn.commit()
        meta_conn.commit()
    except Exception:
        for conn in shard_conns.values():
            conn.rollback()
        meta_conn.rollback()
        raise
    finally:
        for cur in shard_cursors.values():
            cur.close()
        for conn in shard_conns.values():
            conn.close()
        meta_cur.close()
        meta_conn.close()
    return {table: dict(counts) for table, counts in per_table_counts.items()}


def _count_table(db: str, table: str) -> int:
    conn = connect(db)
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(f"SELECT COUNT(*) AS c FROM {table}")
        return int(cur.fetchone()["c"])
    finally:
        cur.close()
        conn.close()


def verify_migration(archived: bool = False) -> dict:
    summary: dict[str, object] = {"counts": {}, "shards": {}}
    source_counts = {table: _count_table(META_DB, table) for table in SHARDED_TABLES if not archived}
    combined_counts: dict[str, int] = {}

    for table, spec in SHARDED_TABLES.items():
        shard_counts = {}
        combined = 0
        for shard_id, shard_db in enumerate(SHARD_DBS):
            count = _count_table(shard_db, table)
            shard_counts[shard_id] = count
            combined += count
        summary["shards"][table] = shard_counts
        combined_counts[table] = combined
        if not archived and combined != source_counts[table]:
            raise RuntimeError(
                f"Count mismatch for {table}: source={source_counts[table]} combined_shards={combined}"
            )

        id_col = spec["id_col"]
        if id_col:
            seen_ids: set[int] = set()
            for shard_db in SHARD_DBS:
                conn = connect(shard_db)
                cur = conn.cursor(dictionary=True)
                try:
                    cur.execute(f"SELECT {id_col}, MemberID FROM {table}")
                    for row in cur.fetchall():
                        if row[id_col] in seen_ids:
                            raise RuntimeError(f"Duplicate {id_col} {row[id_col]} found across shards for {table}")
                        seen_ids.add(row[id_col])
                        if shard_id_for(row["MemberID"]) != SHARD_DBS.index(shard_db):
                            raise RuntimeError(
                                f"Incorrect shard placement for {table} {row[id_col]} / member {row['MemberID']}"
                            )
                finally:
                    cur.close()
                    conn.close()
        else:
            for shard_db in SHARD_DBS:
                conn = connect(shard_db)
                cur = conn.cursor(dictionary=True)
                try:
                    cur.execute("SELECT TeamID, MemberID FROM TeamMember")
                    for row in cur.fetchall():
                        if shard_id_for(row["MemberID"]) != SHARD_DBS.index(shard_db):
                            raise RuntimeError(
                                f"Incorrect shard placement for TeamMember ({row['TeamID']}, {row['MemberID']})"
                            )
                finally:
                    cur.close()
                    conn.close()

    meta_conn = connect(META_DB)
    meta_cur = meta_conn.cursor(dictionary=True)
    try:
        member_total = combined_counts["Member"]
        meta_cur.execute("SELECT COUNT(*) AS c FROM member_directory")
        if int(meta_cur.fetchone()["c"]) != member_total:
            raise RuntimeError("member_directory count does not match total members in shards")

        meta_cur.execute(
            """
            SELECT md.member_id, md.shard_id, md.name, md.role, md.email
            FROM member_directory md
            """
        )
        directory = {row["member_id"]: row for row in meta_cur.fetchall()}
        for shard_id, shard_db in enumerate(SHARD_DBS):
            shard_conn = connect(shard_db)
            shard_cur = shard_conn.cursor(dictionary=True)
            try:
                shard_cur.execute("SELECT MemberID, Name, Role, Email FROM Member")
                for row in shard_cur.fetchall():
                    meta_row = directory.get(row["MemberID"])
                    if not meta_row:
                        raise RuntimeError(f"Missing member_directory row for member {row['MemberID']}")
                    if meta_row["shard_id"] != shard_id:
                        raise RuntimeError(f"member_directory shard mismatch for member {row['MemberID']}")
                    if meta_row["name"] != row["Name"] or meta_row["role"] != row["Role"] or meta_row["email"] != row["Email"]:
                        raise RuntimeError(f"member_directory value mismatch for member {row['MemberID']}")
            finally:
                shard_cur.close()
                shard_conn.close()

        for table_name, (locator_table, locator_id_col) in LOCATOR_TABLES.items():
            meta_cur.execute(f"SELECT COUNT(*) AS c FROM {locator_table}")
            if int(meta_cur.fetchone()["c"]) != combined_counts[table_name]:
                raise RuntimeError(f"{locator_table} count does not match shard rows for {table_name}")

            meta_cur.execute(f"SELECT * FROM {locator_table}")
            locator_rows = meta_cur.fetchall()
            for row in locator_rows:
                shard_db = SHARD_DBS[row["shard_id"]]
                shard_conn = connect(shard_db)
                shard_cur = shard_conn.cursor(dictionary=True)
                try:
                    shard_cur.execute(
                        f"SELECT 1 FROM {table_name} WHERE {SHARDED_TABLES[table_name]['id_col']} = %s AND MemberID = %s",
                        (row[locator_id_col], row["member_id"]),
                    )
                    if not shard_cur.fetchone():
                        raise RuntimeError(
                            f"Locator mismatch: {locator_table} entry {row[locator_id_col]} points to missing shard row"
                        )
                finally:
                    shard_cur.close()
                    shard_conn.close()

        if archived:
            meta_cur.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = %s
                  AND table_name IN ('Member', 'TeamMember', 'PerformanceLog', 'MedicalRecord', 'EquipmentIssue')
                """,
                (META_DB,),
            )
            leftovers = [row["table_name"] for row in meta_cur.fetchall()]
            if leftovers:
                raise RuntimeError(f"Sharded runtime tables still visible in {META_DB}: {', '.join(leftovers)}")
    finally:
        meta_cur.close()
        meta_conn.close()

    summary["counts"] = combined_counts
    return summary


def _drop_member_foreign_keys_from_team() -> None:
    conn = connect(META_DB)
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            """
            SELECT constraint_name
            FROM information_schema.key_column_usage
            WHERE table_schema = %s
              AND table_name = 'Team'
              AND referenced_table_name = 'Member'
            """,
            (META_DB,),
        )
        constraints = [row["constraint_name"] for row in cur.fetchall()]
        for constraint_name in constraints:
            cur.execute(f"ALTER TABLE Team DROP FOREIGN KEY `{constraint_name}`")
        conn.commit()
    finally:
        cur.close()
        conn.close()


def archive_source_tables() -> None:
    ensure_databases(include_legacy=True)
    _drop_member_foreign_keys_from_team()
    conn = connect()
    cur = conn.cursor()
    try:
        for table in SHARDED_TABLES:
            target_name = f"{table}_legacy"
            cur.execute(
                """
                SELECT COUNT(*) FROM information_schema.tables
                WHERE table_schema = %s AND table_name = %s
                """,
                (LEGACY_DB, target_name),
            )
            exists = cur.fetchone()[0]
            if exists:
                raise RuntimeError(f"Archive target {LEGACY_DB}.{target_name} already exists")
        rename_pairs = ", ".join(
            f"{fq(META_DB, table)} TO {fq(LEGACY_DB, f'{table}_legacy')}" for table in SHARDED_TABLES
        )
        cur.execute(f"RENAME TABLE {rename_pairs}")
        conn.commit()
    finally:
        cur.close()
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate member-owned tables from monolith to 3 member shards.")
    parser.add_argument("--reset-targets", action="store_true", help="Clear shard + metadata tables before copying.")
    parser.add_argument("--skip-archive", action="store_true", help="Stop after copy + verification.")
    parser.add_argument("--verify-only", action="store_true", help="Run verification against already-copied data.")
    args = parser.parse_args()

    if MULTI_INSTANCE_SAME_DB_TOPOLOGY:
        raise SystemExit(
            "migrate_to_member_shards.py is the local monolith-to-shards migration tool. "
            "Do not run it against the IITGN multi-instance topology where shard 0/meta/auth all use the same "
            "database name on different MySQL ports."
        )

    print("Preparing shard topology...")
    ensure_databases(include_legacy=not (args.skip_archive or args.verify_only))
    ensure_metadata_tables()
    ensure_shard_tables()

    if not args.verify_only:
        assert_source_tables_exist()
        if args.reset_targets:
            print("Resetting shard targets and metadata tables...")
            reset_targets()
        print("Copying sharded tables into target shards...")
        counts = migrate_data()
        for table, per_shard in counts.items():
            print(f"  {table}: {dict(sorted(per_shard.items()))}")

    print("Verifying shard counts, placement, and locators...")
    summary = verify_migration(archived=False)
    print(f"  Combined shard counts: {summary['counts']}")

    if args.skip_archive or args.verify_only:
        return

    print("Archiving monolithic source tables into legacy database...")
    archive_source_tables()
    print("Verifying cutover safety after archive...")
    verify_migration(archived=True)
    print("Shard migration and archive cutover completed successfully.")


if __name__ == "__main__":
    main()
