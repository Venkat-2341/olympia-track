#!/usr/bin/env python3
"""Bootstrap the Olympia cluster: users, replication, schema, seed, triggers.

Idempotent: safe to run again (it skips seeding when the shard map exists and
leaves running replication alone).

    python scripts/bootstrap_cluster.py                # from backend/
    python scripts/bootstrap_cluster.py --synthetic-members 3000

Connects as MySQL root (``MYSQL_ROOT_PASSWORD``) to every node listed in the
app config (``DB_HOST``/``SHARD_*``/``SHARD_REPLICA_*``).
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import mysql.connector

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from app.config import (  # noqa: E402
    AUTH_DB_NAME,
    DB_BASE_CONFIG,
    INITIAL_ACTIVE_SHARDS,
    SHARD_NODES,
    TRACK_META_DB,
    VIRTUAL_BUCKETS,
)
import seed_data  # noqa: E402
import triggers  # noqa: E402

ROOT_PASSWORD = os.getenv("MYSQL_ROOT_PASSWORD", "rootpw")
APP_USER = DB_BASE_CONFIG["user"]
APP_PASSWORD = DB_BASE_CONFIG["password"]
REPL_USER = os.getenv("REPLICATION_USER", "repl")
REPL_PASSWORD = os.getenv("REPLICATION_PASSWORD", "repl_pw")
SECRET = os.getenv("API_CONTEXT_SECRET")


def log(msg: str) -> None:
    print(f"[bootstrap] {msg}", flush=True)


def connect(host: str, port: int, database: str | None = None, retries: int = 90):
    last = None
    for _ in range(retries):
        try:
            conn = mysql.connector.connect(
                host=host, port=port, user="root", password=ROOT_PASSWORD,
                database=database, connection_timeout=3, autocommit=True,
            )
            return conn
        except mysql.connector.Error as exc:
            last = exc
            time.sleep(2)
    raise SystemExit(f"could not reach {host}:{port}: {last}")


def run_script(cur, path: Path) -> None:
    sql = path.read_text(encoding="utf-8")
    for statement in sql.split(";\n"):
        lines = [line for line in statement.splitlines() if not line.strip().startswith("--")]
        stmt = "\n".join(lines).strip().rstrip(";")
        if not stmt:
            continue
        try:
            cur.execute(stmt)
        except mysql.connector.Error as exc:
            if exc.errno == 1061:  # duplicate index name -> already applied
                continue
            raise


def ensure_app_user(cur, databases: list[str], read_only: bool = False) -> None:
    cur.execute("SET SESSION sql_log_bin = 0")
    cur.execute(f"CREATE USER IF NOT EXISTS '{APP_USER}'@'%' IDENTIFIED BY %s", (APP_PASSWORD,))
    for db in databases:
        privs = "SELECT" if read_only else "ALL PRIVILEGES"
        cur.execute(f"GRANT {privs} ON `{db}`.* TO '{APP_USER}'@'%'")
    cur.execute(f"GRANT REPLICATION CLIENT ON *.* TO '{APP_USER}'@'%'")
    cur.execute("SET SESSION sql_log_bin = 1")


# ---------------------------------------------------------------------------
def setup_replication(node) -> None:
    if node.replica is None:
        return
    src = connect(node.primary.host, node.primary.port)
    rep = connect(node.replica.host, node.replica.port)
    sc, rc = src.cursor(dictionary=True), rep.cursor(dictionary=True)

    rc.execute("SHOW REPLICA STATUS")
    status = rc.fetchone()
    if status and status.get("Replica_IO_Running") == "Yes":
        log(f"shard-{node.shard_id}: replication already running")
        return

    sc.execute("SET SESSION sql_log_bin = 0")
    sc.execute(f"CREATE USER IF NOT EXISTS '{REPL_USER}'@'%' IDENTIFIED WITH mysql_native_password BY %s", (REPL_PASSWORD,))
    sc.execute(f"GRANT REPLICATION SLAVE ON *.* TO '{REPL_USER}'@'%'")
    sc.execute("SET SESSION sql_log_bin = 1")
    sc.execute("SELECT @@GLOBAL.gtid_executed AS g")
    source_gtids = sc.fetchone()["g"].replace("\n", "")

    rc.execute("SET GLOBAL super_read_only = OFF")
    rc.execute("STOP REPLICA")
    rc.execute("RESET REPLICA ALL")
    rc.execute("RESET MASTER")
    # Everything the source did *before* now (users created by the docker
    # entrypoint, ...) is marked as already applied, so the replica only
    # replays what the bootstrap does next - the schema and data.
    if source_gtids:
        rc.execute("SET GLOBAL gtid_purged = %s", (source_gtids,))
    src_host = os.getenv(f"REPLICATION_SOURCE_HOST_{node.shard_id}", node.primary.host)
    src_port = int(os.getenv(f"REPLICATION_SOURCE_PORT_{node.shard_id}", node.primary.port))
    rc.execute(
        "CHANGE REPLICATION SOURCE TO SOURCE_HOST=%s, SOURCE_PORT=%s, SOURCE_USER=%s, "
        "SOURCE_PASSWORD=%s, SOURCE_AUTO_POSITION=1, GET_SOURCE_PUBLIC_KEY=1, "
        "SOURCE_CONNECT_RETRY=5, SOURCE_RETRY_COUNT=100000",
        (src_host, src_port, REPL_USER, REPL_PASSWORD),
    )
    rc.execute("START REPLICA")
    ensure_app_user(rc, [node.replica.database], read_only=True)
    rc.execute("SET GLOBAL super_read_only = ON")
    log(f"shard-{node.shard_id}: replica {node.replica.label} following {src_host}:{src_port}")


# ---------------------------------------------------------------------------
def _date(value: str) -> date:
    return date.fromisoformat(value)


def synthetic_rows(count: int, start_id: int, ids: dict) -> dict[str, list[tuple]]:
    rng = random.Random(42)
    first = ["Aditi", "Rahul", "Sneha", "Karan", "Ishaan", "Tara", "Nikhil", "Zoya", "Om", "Lavanya", "Yash", "Myra"]
    last = ["Rao", "Shah", "Menon", "Bose", "Kulkarni", "Gill", "Das", "Pillai", "Saxena", "Chopra"]
    metrics = [(1, "100m Time (s)", 10.5, 13.0), (2, "Goals Scored", 0, 4), (3, "Matches Won", 0, 6),
               (4, "Runs Scored", 0, 120), (5, "Points Per Game", 2, 30), (6, "Aces Per Match", 0, 9),
               (8, "50m Freestyle Time (s)", 24, 40)]
    conditions = ["Ankle Sprain", "Hamstring Strain", "Shin Splints", "Tennis Elbow", "Muscle Cramp"]
    out = {k: [] for k in ("Member", "TeamMember", "PerformanceLog", "MedicalRecord", "EquipmentIssue", "directory")}
    base = date(2024, 1, 1)
    for i in range(count):
        mid = start_id + i
        name = f"{rng.choice(first)} {rng.choice(last)}"
        email = f"member{mid}@olympia.test"
        role = "Coach" if rng.random() < 0.05 else "Player"
        join = base + timedelta(days=rng.randint(0, 600))
        out["Member"].append((mid, name, None, rng.randint(17, 45), email, f"9{mid:09d}",
                              rng.choice("MF"), role, join.isoformat()))
        out["directory"].append((mid, name, role, email))
        if role == "Player":
            for team in rng.sample(range(1, 16), rng.randint(0, 2)):
                out["TeamMember"].append((team, mid, join.isoformat(), None, False))
            for _ in range(rng.randint(1, 4)):
                sport, metric, lo, hi = rng.choice(metrics)
                ids["LogID"] += 1
                out["PerformanceLog"].append((ids["LogID"], mid, sport, metric, round(rng.uniform(lo, hi), 2),
                                              (join + timedelta(days=rng.randint(1, 300))).isoformat()))
            if rng.random() < 0.3:
                ids["RecordID"] += 1
                d = join + timedelta(days=rng.randint(1, 300))
                out["MedicalRecord"].append((ids["RecordID"], mid, rng.choice(conditions), d.isoformat(),
                                             (d + timedelta(days=14)).isoformat(), "Recovered"))
            if rng.random() < 0.3:
                ids["IssueID"] += 1
                d = join + timedelta(days=rng.randint(1, 300))
                out["EquipmentIssue"].append((ids["IssueID"], rng.randint(1, 15), mid, d.isoformat(),
                                              (d + timedelta(days=2)).isoformat(), 1))
    return out


def seed(primary, shard_conns: dict[int, object], synthetic: int) -> None:
    pc = primary.cursor(dictionary=True)
    pc.execute("SET @api_context = %s", (SECRET,))
    pc.execute(f"SELECT COUNT(*) AS n FROM {TRACK_META_DB}.shard_map")
    if pc.fetchone()["n"] > 0:
        log("already seeded - skipping data load")
        return

    run_script(pc, BACKEND / "sql" / "cluster" / "seed_global.sql")
    active = sorted(INITIAL_ACTIVE_SHARDS)
    owner = {b: active[b % len(active)] for b in range(VIRTUAL_BUCKETS)}
    pc.executemany(
        f"INSERT INTO {TRACK_META_DB}.shard_map (bucket_id, shard_id) VALUES (%s, %s)",
        list(owner.items()),
    )
    route = lambda member_id: owner[member_id % VIRTUAL_BUCKETS]  # noqa: E731

    ids = {"LogID": 20, "RecordID": 15, "IssueID": 18}
    rows = {
        "Member": [tuple(r) for r in seed_data.MEMBER_ROWS],
        "TeamMember": [tuple(r) for r in seed_data.TEAMMEMBER_ROWS],
        "PerformanceLog": [tuple(r) for r in seed_data.PERFORMANCELOG_ROWS],
        "MedicalRecord": [tuple(r) for r in seed_data.MEDICALRECORD_ROWS],
        "EquipmentIssue": [tuple(r) for r in seed_data.EQUIPMENTISSUE_ROWS],
    }
    directory = [(r[0], r[1], r[7], r[4]) for r in rows["Member"]]
    if synthetic:
        extra = synthetic_rows(synthetic, 1000, ids)
        for table in rows:
            rows[table].extend(extra[table])
        directory.extend(extra["directory"])
        log(f"generated {synthetic} synthetic members")

    member_col = {"Member": 0, "TeamMember": 1, "PerformanceLog": 1, "MedicalRecord": 1, "EquipmentIssue": 2}
    widths = {"Member": 9, "TeamMember": 5, "PerformanceLog": 6, "MedicalRecord": 6, "EquipmentIssue": 6}
    for table in ("Member", "TeamMember", "PerformanceLog", "MedicalRecord", "EquipmentIssue"):
        per_shard: dict[int, list[tuple]] = {}
        for row in rows[table]:
            per_shard.setdefault(route(row[member_col[table]]), []).append(row)
        for shard_id, shard_rows in per_shard.items():
            cur = shard_conns[shard_id].cursor()
            cur.execute("SET @api_context = %s", (SECRET,))
            ph = ", ".join(["%s"] * widths[table])
            for i in range(0, len(shard_rows), 1000):
                cur.executemany(f"INSERT INTO {table} VALUES ({ph})", shard_rows[i:i + 1000])
        log(f"{table}: {len(rows[table])} rows -> " + ", ".join(f"shard-{s}:{len(v)}" for s, v in sorted(per_shard.items())))

    pc.executemany(
        f"INSERT INTO {TRACK_META_DB}.member_directory (member_id, shard_id, name, role, email) VALUES (%s, %s, %s, %s, %s)",
        [(m, route(m), n, r, e) for m, n, r, e in directory],
    )
    for table, locator, col, pk_i, m_i in (
        ("PerformanceLog", "performance_log_locator", "log_id", 0, 1),
        ("MedicalRecord", "medical_record_locator", "record_id", 0, 1),
        ("EquipmentIssue", "equipment_issue_locator", "issue_id", 0, 2),
    ):
        pc.executemany(
            f"INSERT INTO {TRACK_META_DB}.{locator} ({col}, member_id, shard_id) VALUES (%s, %s, %s)",
            [(r[pk_i], r[m_i], route(r[m_i])) for r in rows[table]],
        )
    max_member = max(r[0] for r in rows["Member"])
    pc.executemany(
        f"INSERT INTO {TRACK_META_DB}.id_counters (entity_name, next_id) VALUES (%s, %s)",
        [("MemberID", max_member + 1), ("LogID", ids["LogID"] + 1), ("RecordID", ids["RecordID"] + 1), ("IssueID", ids["IssueID"] + 1)],
    )
    pc.executemany(
        f"INSERT INTO {AUTH_DB_NAME}.users (username, password_hash, role, member_id) VALUES (%s, %s, %s, %s)",
        [tuple(u) for u in seed_data.USER_ROWS],
    )
    log(f"seeded {len(directory)} members across shards {active} ({VIRTUAL_BUCKETS} buckets)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--synthetic-members", type=int, default=int(os.getenv("SYNTHETIC_MEMBERS", "0")))
    args = parser.parse_args()
    if not SECRET:
        raise SystemExit("API_CONTEXT_SECRET must be set")

    log(f"primary {DB_BASE_CONFIG['host']}:{DB_BASE_CONFIG['port']}")
    primary = connect(DB_BASE_CONFIG["host"], DB_BASE_CONFIG["port"])
    shard_conns = {}
    for node in SHARD_NODES:
        log(f"shard-{node.shard_id} {node.primary.label}" + (f" (replica {node.replica.label})" if node.replica else ""))
        shard_conns[node.shard_id] = connect(node.primary.host, node.primary.port)

    # 1. users + replication first, so schema/data flow to replicas
    ensure_app_user(primary.cursor(), [AUTH_DB_NAME, TRACK_META_DB])
    for node in SHARD_NODES:
        ensure_app_user(shard_conns[node.shard_id].cursor(), [node.primary.database])
        setup_replication(node)

    # 2. schema
    pc = primary.cursor()
    run_script(pc, BACKEND / "sql" / "cluster" / "primary.sql")
    for node in SHARD_NODES:
        cur = shard_conns[node.shard_id].cursor()
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{node.primary.database}`")
        cur.execute(f"USE `{node.primary.database}`")
        run_script(cur, BACKEND / "sql" / "cluster" / "shard.sql")
        shard_conns[node.shard_id].database = node.primary.database
    log("schema applied")

    # 3. data
    seed(primary, shard_conns, args.synthetic_members)

    # 4. tamper-detection triggers (after seeding so the seed isn't flagged)
    for stmt in triggers.primary_triggers(SECRET, TRACK_META_DB, AUTH_DB_NAME):
        pc.execute(stmt)
    for node in SHARD_NODES:
        cur = shard_conns[node.shard_id].cursor()
        for stmt in triggers.shard_triggers(SECRET, node.primary.database):
            cur.execute(stmt)
    log("tamper-detection triggers installed")
    log("done")


if __name__ == "__main__":
    main()
