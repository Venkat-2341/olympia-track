#!/usr/bin/env python3

"""
benchmark.py - Measure API endpoint latency and shard-aware SQL workloads.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from pathlib import Path
from urllib.parse import urlparse

import mysql.connector
import requests
from dotenv import load_dotenv

# Prefer backend/.env (repo standard), then local working-directory .env.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")
load_dotenv()

BASE_URL = os.getenv("TEST_BASE_URL", "http://localhost:8000")
RESULTS_DIR = Path(__file__).parent / "results"
RESULTS_DIR.mkdir(exist_ok=True)

TEAM_DB = os.getenv("TEAM_DB", "").strip() or None
DB_PORT = int(os.getenv("DB_PORT", "3306"))


def _env_int_list(name: str, default: str) -> list[int]:
    return [int(item.strip()) for item in os.getenv(name, default).split(",") if item.strip()]


DB_CONFIG = {
    "host": os.getenv("DB_HOST", "127.0.0.1"),
    "user": os.getenv("DB_USER", "olympia_app"),
    "password": os.getenv("DB_PASSWORD", "olympia_pass"),
}
AUTH_DB_NAME = os.getenv("AUTH_DB_NAME", TEAM_DB or "olympia_auth")
TRACK_META_DB = os.getenv("TRACK_META_DB", TEAM_DB or "olympia_track")
TRACK_SHARD_DBS = [
    db.strip()
    for db in os.getenv(
        "TRACK_SHARD_DBS",
        ",".join([TEAM_DB] * 3) if TEAM_DB else "olympia_track_shard_0,olympia_track_shard_1,olympia_track_shard_2",
    ).split(",")
    if db.strip()
]
SHARD_PORTS = _env_int_list(
    "SHARD_PORTS",
    ",".join(str(DB_PORT) for _ in range(len(TRACK_SHARD_DBS) or 3)),
)
if len(SHARD_PORTS) != len(TRACK_SHARD_DBS):
    raise RuntimeError("SHARD_PORTS must contain exactly one port per shard database.")

CREDENTIALS = {
    "admin": {
        "username": os.getenv("ADMIN_USERNAME", "vikram_admin"),
        "password": os.getenv("ADMIN_PASSWORD", "admin123"),
    },
    "coach": {
        "username": os.getenv("COACH_USERNAME", "raj_coach"),
        "password": os.getenv("COACH_PASSWORD", "coach123"),
    },
    "player": {
        "username": os.getenv("PLAYER_USERNAME", "aarav_player"),
        "password": os.getenv("PLAYER_PASSWORD", "player123"),
    },
}

N_REQUESTS = 100


def connect_db(database: str, *, port: int | None = None):
    return mysql.connector.connect(**DB_CONFIG, port=port or DB_PORT, database=database)


def compute_shard_id(member_id: int) -> int:
    return member_id % len(TRACK_SHARD_DBS)


def meta_target() -> dict:
    return {"db": TRACK_META_DB, "port": DB_PORT}


def auth_target() -> dict:
    return {"db": AUTH_DB_NAME, "port": DB_PORT}


def shard_target(shard_id: int) -> dict:
    return {"db": TRACK_SHARD_DBS[shard_id], "port": SHARD_PORTS[shard_id], "shard_id": shard_id}


def get_sample_ids() -> dict:
    ids = {}
    conn = connect_db(TRACK_META_DB, port=DB_PORT)
    cur = conn.cursor(dictionary=True)
    try:
        for table, col in [
            ("Team", "TeamID"),
            ("Event", "EventID"),
            ("Tournament", "TournamentID"),
            ("Equipment", "EquipmentID"),
        ]:
            cur.execute(f"SELECT {col} FROM {table} ORDER BY {col} LIMIT 1")
            row = cur.fetchone()
            ids[table] = row[col] if row else 1

        cur.execute(
            """
            SELECT member_id, role
            FROM member_directory
            WHERE role IN ('Coach', 'Player')
            ORDER BY member_id
            """
        )
        rows = cur.fetchall()
        ids["CoachMemberID"] = next((row["member_id"] for row in rows if row["role"] == "Coach"), 13)
        ids["PlayerMemberID"] = next((row["member_id"] for row in rows if row["role"] == "Player"), 1)
        ids["Member"] = ids["PlayerMemberID"]
    finally:
        cur.close()
        conn.close()
    return ids


def login(role: str) -> requests.Session:
    session = requests.Session()
    response = session.post(f"{BASE_URL}/auth/login", json=CREDENTIALS[role])
    response.raise_for_status()
    return session


def ensure_api_reachable() -> None:
    health_url = f"{BASE_URL}/health"
    try:
        response = requests.get(health_url, timeout=3)
        response.raise_for_status()
    except requests.RequestException as exc:
        parsed = urlparse(BASE_URL)
        port = parsed.port or 8000
        raise RuntimeError(
            "API is unreachable for benchmarking. "
            f"Tried {health_url}. "
            f"Start the API on port {port} (for example: `uvicorn app.main:app --reload --port {port}`) "
            "or set TEST_BASE_URL to the running API URL."
        ) from exc


def bench(session: requests.Session, method: str, url: str, n: int = N_REQUESTS) -> dict:
    latencies = []
    errors = 0
    for _ in range(n):
        t0 = time.perf_counter()
        try:
            response = session.request(method, url)
            if response.status_code >= 500:
                errors += 1
        except Exception:
            errors += 1
        latencies.append((time.perf_counter() - t0) * 1000)
    latencies.sort()
    return {
        "min": round(latencies[0], 2),
        "mean": round(statistics.mean(latencies), 2),
        "p95": round(latencies[min(int(0.95 * n), n - 1)], 2),
        "max": round(latencies[-1], 2),
        "errors": errors,
    }


def execute_workload(workload: list[dict]) -> None:
    conns: dict[tuple[str, int], mysql.connector.MySQLConnection] = {}
    cursors: dict[tuple[str, int], mysql.connector.cursor.MySQLCursor] = {}
    try:
        for item in workload:
            db_name = item["db"]
            port = item.get("port", DB_PORT)
            target_key = (db_name, port)
            if target_key not in conns:
                conns[target_key] = connect_db(db_name, port=port)
                cursors[target_key] = conns[target_key].cursor(dictionary=True)
            cursor = cursors[target_key]
            cursor.execute(item["sql"], item.get("params", ()))
            cursor.fetchall()
    finally:
        for cursor in cursors.values():
            cursor.close()
        for conn in conns.values():
            conn.close()


def measure_sql_workload(workload: list[dict], n: int = N_REQUESTS) -> dict:
    times = []
    execute_workload(workload)
    for _ in range(n):
        t0 = time.perf_counter()
        execute_workload(workload)
        times.append((time.perf_counter() - t0) * 1000)
    times.sort()
    return {
        "min": round(times[0], 3),
        "mean": round(statistics.mean(times), 3),
        "p95": round(times[min(int(0.95 * len(times)), len(times) - 1)], 3),
        "max": round(times[-1], 3),
    }


def run_explain_workload(workload: list[dict]) -> list[dict]:
    plans = []
    for item in workload:
        conn = connect_db(item["db"], port=item.get("port", DB_PORT))
        cur = conn.cursor(dictionary=True)
        try:
            cur.execute(f"EXPLAIN {item['sql']}", item.get("params", ()))
            plans.append(
                {
                    "db": item["db"],
                    "port": item.get("port", DB_PORT),
                    "label": item.get("label"),
                    "sql": item["sql"],
                    "plan": cur.fetchall(),
                }
            )
        finally:
            cur.close()
            conn.close()
    return plans


def fmt_explain(plans: list[dict]) -> str:
    if not plans:
        return "  (no rows)"
    lines = []
    for plan_entry in plans:
        lines.append(
            f"[db={plan_entry['db']} port={plan_entry.get('port', DB_PORT)}] "
            f"{plan_entry.get('label') or ''}".rstrip()
        )
        for row in plan_entry["plan"]:
            lines.append(
                f"  table={row.get('table')} | type={row.get('type')} | "
                f"possible_keys={row.get('possible_keys')} | key={row.get('key')} | "
                f"rows={row.get('rows')} | Extra={row.get('Extra')}"
            )
    return "\n".join(lines)


def build_endpoints(ids: dict) -> list:
    tid = ids["Team"]
    eid = ids["Event"]
    tnid = ids["Tournament"]
    pmid = ids["PlayerMemberID"]
    return [
        ("GET /api/members [admin]", "admin", "GET", "/api/members"),
        ("GET /api/members [coach]", "coach", "GET", "/api/members"),
        ("GET /api/members/me [player]", "player", "GET", "/api/members/me"),
        (f"GET /api/members/{pmid} [admin]", "admin", "GET", f"/api/members/{pmid}"),
        (f"GET /api/members/{pmid} [coach]", "coach", "GET", f"/api/members/{pmid}"),
        ("GET /api/teams [admin]", "admin", "GET", "/api/teams"),
        (f"GET /api/teams/{tid} [admin]", "admin", "GET", f"/api/teams/{tid}"),
        ("GET /api/tournaments [admin]", "admin", "GET", "/api/tournaments"),
        ("GET /api/events [admin]", "admin", "GET", "/api/events"),
        (f"GET /api/events?tournament_id={tnid}", "admin", "GET", f"/api/events?tournament_id={tnid}"),
        ("GET /api/events?sport_id=1", "admin", "GET", "/api/events?sport_id=1"),
        (f"GET /api/events/{eid} [admin]", "admin", "GET", f"/api/events/{eid}"),
        ("GET /api/equipment [admin]", "admin", "GET", "/api/equipment"),
        ("GET /api/equipment/issues [admin]", "admin", "GET", "/api/equipment/issues"),
        ("GET /api/equipment/issues [player]", "player", "GET", "/api/equipment/issues"),
        ("GET /api/performance-logs [admin]", "admin", "GET", "/api/performance-logs"),
        ("GET /api/performance-logs [coach]", "coach", "GET", "/api/performance-logs"),
        ("GET /api/performance-logs [player]", "player", "GET", "/api/performance-logs"),
        (f"GET /api/medical-records/{pmid} [admin]", "admin", "GET", f"/api/medical-records/{pmid}"),
        ("GET /admin/audit-log", "admin", "GET", "/admin/audit-log"),
        ("GET /admin/verify-audit", "admin", "GET", "/admin/verify-audit"),
    ]


def build_sql_workloads(ids: dict) -> dict[str, list[dict]]:
    player_id = ids["PlayerMemberID"]
    coach_id = ids["CoachMemberID"]
    team_id = ids["Team"]
    event_id = ids["Event"]
    tournament_id = ids["Tournament"]
    player_shard_id = compute_shard_id(player_id)
    player_shard = shard_target(player_shard_id)

    workloads = {
        "GET /api/members [admin]": [
            {**shard_target(shard_id), "label": f"shard_{shard_id}.Member fanout", "sql": "SELECT * FROM Member ORDER BY MemberID"}
            for shard_id in range(len(TRACK_SHARD_DBS))
        ],
        f"GET /api/members/{player_id} [admin]": [
            {**player_shard, "label": "member lookup", "sql": "SELECT * FROM Member WHERE MemberID = %s", "params": (player_id,)},
            {
                **player_shard,
                "label": "member teams",
                "sql": f"""
                    SELECT t.TeamID, t.TeamName, tm.Position, tm.IsCaptain, s.SportName
                    FROM TeamMember tm
                    JOIN {TRACK_META_DB}.Team t ON tm.TeamID = t.TeamID
                    JOIN {TRACK_META_DB}.Sport s ON t.SportID = s.SportID
                    WHERE tm.MemberID = %s
                """,
                "params": (player_id,),
            },
            {
                **player_shard,
                "label": "member performance",
                "sql": f"""
                    SELECT pl.*, s.SportName
                    FROM PerformanceLog pl
                    JOIN {TRACK_META_DB}.Sport s ON pl.SportID = s.SportID
                    WHERE pl.MemberID = %s
                    ORDER BY pl.RecordDate DESC
                """,
                "params": (player_id,),
            },
            {
                **player_shard,
                "label": "member medical",
                "sql": "SELECT * FROM MedicalRecord WHERE MemberID = %s ORDER BY DiagnosisDate DESC",
                "params": (player_id,),
            },
        ],
        "GET /api/teams [admin]": [
            {
                **meta_target(),
                "label": "global teams",
                "sql": """
                    SELECT t.*, s.SportName, md.name AS CoachName
                    FROM Team t
                    JOIN Sport s ON t.SportID = s.SportID
                    LEFT JOIN member_directory md ON t.CoachID = md.member_id
                    ORDER BY t.TeamID
                """,
            }
        ],
        f"GET /api/teams/{team_id} [admin]": [
            {
                **meta_target(),
                "label": "team header",
                "sql": """
                    SELECT t.*, s.SportName, md.name AS CoachName
                    FROM Team t
                    JOIN Sport s ON t.SportID = s.SportID
                    LEFT JOIN member_directory md ON t.CoachID = md.member_id
                    WHERE t.TeamID = %s
                """,
                "params": (team_id,),
            },
            *[
                {
                    **shard_target(shard_id),
                    "label": f"shard_{shard_id}.roster shard",
                    "sql": "SELECT tm.*, m.Name, m.Role, m.Email FROM TeamMember tm JOIN Member m ON tm.MemberID = m.MemberID WHERE tm.TeamID = %s",
                    "params": (team_id,),
                }
                for shard_id in range(len(TRACK_SHARD_DBS))
            ],
        ],
        "GET /api/events [admin]": [
            {
                **meta_target(),
                "label": "events list",
                "sql": """
                    SELECT e.*, s.SportName, v.VenueName, t.TournamentName
                    FROM Event e
                    JOIN Sport s ON e.SportID = s.SportID
                    JOIN Venue v ON e.VenueID = v.VenueID
                    LEFT JOIN Tournament t ON e.TournamentID = t.TournamentID
                    ORDER BY e.EventDate DESC
                """,
            }
        ],
        f"GET /api/events?tournament_id={tournament_id}": [
            {
                **meta_target(),
                "label": "events by tournament",
                "sql": """
                    SELECT e.*, s.SportName, v.VenueName, t.TournamentName
                    FROM Event e
                    JOIN Sport s ON e.SportID = s.SportID
                    JOIN Venue v ON e.VenueID = v.VenueID
                    LEFT JOIN Tournament t ON e.TournamentID = t.TournamentID
                    WHERE e.TournamentID = %s
                    ORDER BY e.EventDate DESC
                """,
                "params": (tournament_id,),
            }
        ],
        "GET /api/events?sport_id=1": [
            {
                **meta_target(),
                "label": "events by sport",
                "sql": """
                    SELECT e.*, s.SportName, v.VenueName, t.TournamentName
                    FROM Event e
                    JOIN Sport s ON e.SportID = s.SportID
                    JOIN Venue v ON e.VenueID = v.VenueID
                    LEFT JOIN Tournament t ON e.TournamentID = t.TournamentID
                    WHERE e.SportID = 1
                    ORDER BY e.EventDate DESC
                """,
            }
        ],
        f"GET /api/events/{event_id} [admin]": [
            {
                **meta_target(),
                "label": "event detail",
                "sql": """
                    SELECT e.*, s.SportName, v.VenueName, t.TournamentName
                    FROM Event e
                    JOIN Sport s ON e.SportID = s.SportID
                    JOIN Venue v ON e.VenueID = v.VenueID
                    LEFT JOIN Tournament t ON e.TournamentID = t.TournamentID
                    WHERE e.EventID = %s
                """,
                "params": (event_id,),
            }
        ],
        "GET /api/equipment/issues [admin]": [
            *[
                {
                    **shard_target(shard_id),
                    "label": f"shard_{shard_id}.issue fanout",
                    "sql": f"""
                        SELECT ei.*, e.EquipmentName, m.Name AS MemberName
                        FROM EquipmentIssue ei
                        JOIN {TRACK_META_DB}.Equipment e ON ei.EquipmentID = e.EquipmentID
                        JOIN Member m ON ei.MemberID = m.MemberID
                        ORDER BY ei.IssueDate DESC
                    """,
                }
                for shard_id in range(len(TRACK_SHARD_DBS))
            ]
        ],
        "GET /api/equipment/issues [player]": [
            {
                **player_shard,
                "label": "player issue lookup",
                "sql": f"""
                    SELECT ei.*, e.EquipmentName, m.Name AS MemberName
                    FROM EquipmentIssue ei
                    JOIN {TRACK_META_DB}.Equipment e ON ei.EquipmentID = e.EquipmentID
                    JOIN Member m ON ei.MemberID = m.MemberID
                    WHERE ei.MemberID = %s
                    ORDER BY ei.IssueDate DESC
                """,
                "params": (player_id,),
            }
        ],
        "GET /api/performance-logs [admin]": [
            *[
                {
                    **shard_target(shard_id),
                    "label": f"shard_{shard_id}.performance fanout",
                    "sql": f"""
                        SELECT pl.*, m.Name AS MemberName, s.SportName
                        FROM PerformanceLog pl
                        JOIN Member m ON pl.MemberID = m.MemberID
                        JOIN {TRACK_META_DB}.Sport s ON pl.SportID = s.SportID
                        ORDER BY pl.RecordDate DESC
                    """,
                }
                for shard_id in range(len(TRACK_SHARD_DBS))
            ]
        ],
        "GET /api/performance-logs [coach]": [
            *[
                {
                    **shard_target(shard_id),
                    "label": f"shard_{shard_id}.coach performance",
                    "sql": f"""
                        SELECT pl.*, m.Name AS MemberName, s.SportName
                        FROM PerformanceLog pl
                        JOIN Member m ON pl.MemberID = m.MemberID
                        JOIN {TRACK_META_DB}.Sport s ON pl.SportID = s.SportID
                        WHERE pl.MemberID IN (
                            SELECT tm.MemberID
                            FROM TeamMember tm
                            JOIN {TRACK_META_DB}.Team t ON tm.TeamID = t.TeamID
                            WHERE t.CoachID = %s
                        )
                        ORDER BY pl.RecordDate DESC
                    """,
                    "params": (coach_id,),
                }
                for shard_id in range(len(TRACK_SHARD_DBS))
            ]
        ],
        "GET /api/performance-logs [player]": [
            {
                **player_shard,
                "label": "player performance",
                "sql": f"""
                    SELECT pl.*, m.Name AS MemberName, s.SportName
                    FROM PerformanceLog pl
                    JOIN Member m ON pl.MemberID = m.MemberID
                    JOIN {TRACK_META_DB}.Sport s ON pl.SportID = s.SportID
                    WHERE pl.MemberID = %s
                    ORDER BY pl.RecordDate DESC
                """,
                "params": (player_id,),
            }
        ],
        f"GET /api/medical-records/{player_id} [admin]": [
            {
                **player_shard,
                "label": "player medical",
                "sql": "SELECT * FROM MedicalRecord WHERE MemberID = %s ORDER BY DiagnosisDate DESC",
                "params": (player_id,),
            }
        ],
        "GET /admin/audit-log": [
            {**auth_target(), "label": "audit log", "sql": "SELECT * FROM audit_log ORDER BY log_id DESC LIMIT %s", "params": (100,)}
        ],
    }
    return workloads


def run_mode(mode: str, ids: dict, n_requests: int, endpoints_override: list | None = None):
    endpoints = endpoints_override or build_endpoints(ids)
    sql_workloads = build_sql_workloads(ids)
    print(f"\n{'=' * 60}")
    print(f"  Mode: {mode.upper()}  |  {n_requests} requests per endpoint")
    print(f"{'=' * 60}\n")
    sessions = {role: login(role) for role in ("admin", "coach", "player")}
    results = {}

    print("  Benchmarking API Latency...")
    for label, role, method, path in endpoints:
        url = BASE_URL + path
        print(f"  {label:<52}", end=" ", flush=True)
        stats = bench(sessions[role], method, url, n=n_requests)
        results[label] = stats
        print(f"mean={stats['mean']:6.1f}ms  p95={stats['p95']:6.1f}ms  errors={stats['errors']}")

    sql_results = {}
    explain_out = {}
    print("\n  Benchmarking SQL Workloads...")
    for label, workload in sql_workloads.items():
        print(f"  {label:<52}", end=" ", flush=True)
        stats = measure_sql_workload(workload, n=n_requests)
        sql_results[label] = stats
        explain_out[label] = run_explain_workload(workload)
        print(f"mean={stats['mean']:6.3f}ms  p95={stats['p95']:6.3f}ms")

    out_file = RESULTS_DIR / f"{mode}.json"
    out_file.write_text(
        json.dumps({"results": results, "sql_results": sql_results, "explain": explain_out}, indent=2, default=str)
    )

    exp_file = RESULTS_DIR / f"{mode}_explain.txt"
    with exp_file.open("w", encoding="utf-8") as handle:
        for label, plans in explain_out.items():
            handle.write(f"\n{'-' * 60}\n{label}\n{'-' * 60}\n")
            handle.write(fmt_explain(plans) + "\n")
    print(f"\n  Results -> {out_file}")
    print(f"  EXPLAIN -> {exp_file}")
    return results


def print_slowest(n: int = 5):
    before_file = RESULTS_DIR / "before.json"
    if not before_file.exists():
        print("ERROR: Run --mode before first.")
        return
    results = json.loads(before_file.read_text())["results"]
    ranked = sorted(results.items(), key=lambda item: item[1]["p95"], reverse=True)
    print(f"\nTop {n} slowest endpoints by p95 latency:\n")
    for i, (label, stats) in enumerate(ranked[:n], 1):
        print(f"  {i}. {label}")
        print(f"     mean={stats['mean']}ms  p95={stats['p95']}ms  max={stats['max']}ms\n")


def generate_report():
    before_file = RESULTS_DIR / "before.json"
    after_file = RESULTS_DIR / "after.json"
    for path in (before_file, after_file):
        if not path.exists():
            print(f"ERROR: {path.name} not found.")
            return
    before_data = json.loads(before_file.read_text())
    after_data = json.loads(after_file.read_text())
    before = before_data["results"]
    after = after_data["results"]
    before_sql = before_data.get("sql_results", {})
    after_sql = after_data.get("sql_results", {})
    before_exp = before_data.get("explain", {})
    after_exp = after_data.get("explain", {})

    lines = [
        "# SQL Indexing Benchmark Report\n",
        "## Response Time Comparison (ms)\n",
        "| Endpoint | Before mean | After mean | Before p95 | After p95 | Delta p95 (ms) |",
        "|----------|-------------|------------|------------|-----------|----------------|",
    ]
    for label in sorted(after.keys(), key=lambda key: before.get(key, {}).get("p95", 0), reverse=True):
        b = before.get(label, {})
        a = after[label]
        delta = round(b.get("p95", 0) - a.get("p95", 0), 2)
        lines.append(
            f"| `{label}` | {b.get('mean', '-')} | {a['mean']} | {b.get('p95', '-')} | {a['p95']} | {delta} |"
        )

    lines.append("\n## SQL Workload Comparison (ms)\n")
    lines.append("| Workload | Before mean | After mean | Before p95 | After p95 | Delta p95 |")
    lines.append("|----------|-------------|------------|------------|-----------|-----------|")
    for label in sorted(set(before_sql) | set(after_sql)):
        if label not in before_sql or label not in after_sql:
            continue
        b = before_sql[label]
        a = after_sql[label]
        delta = round(b.get("p95", 0) - a.get("p95", 0), 3)
        lines.append(
            f"| `{label}` | {b.get('mean', '-')} | {a.get('mean', '-')} | {b.get('p95', '-')} | {a.get('p95', '-')} | {delta} |"
        )

    lines.append("\n## EXPLAIN Access Plan Changes\n")
    for label in sorted(after_exp):
        lines.extend(
            [
                f"### `{label}`\n",
                "**Before:**\n```",
                fmt_explain(before_exp.get(label, [])),
                "```\n**After:**\n```",
                fmt_explain(after_exp.get(label, [])),
                "```\n",
            ]
        )

    report = RESULTS_DIR / "report.md"
    report.write_text("\n".join(lines), encoding="utf-8")
    print(f"Report saved -> {report}")


def main():
    parser = argparse.ArgumentParser(description="Olympia Track benchmark tool")
    parser.add_argument("--mode", choices=["before", "after"], help="before: baseline; after: re-bench slowest N")
    parser.add_argument("--report", action="store_true", help="Generate before/after comparison report")
    parser.add_argument("--slowest", action="store_true", help="Print slowest endpoints from before.json")
    parser.add_argument("--top", type=int, default=5, help="N slowest endpoints (default 5)")
    parser.add_argument("--n", type=int, default=N_REQUESTS, help="Requests per endpoint (default 100)")
    args = parser.parse_args()

    if args.report:
        generate_report()
        return
    if args.slowest:
        print_slowest(args.top)
        return

    ids = get_sample_ids()
    print(f"Sample IDs from DB: {ids}")
    print(f"Benchmark target: {BASE_URL}")
    try:
        ensure_api_reachable()
    except RuntimeError as exc:
        parser.exit(1, f"ERROR: {exc}\n")
    if args.mode == "before":
        run_mode("before", ids, n_requests=args.n)
    elif args.mode == "after":
        before_file = RESULTS_DIR / "before.json"
        if not before_file.exists():
            print("ERROR: Run --mode before first.")
            return
        results = json.loads(before_file.read_text())["results"]
        ranked = sorted(results.items(), key=lambda item: item[1]["p95"], reverse=True)
        slowest = {label for label, _ in ranked[: args.top]}
        endpoints = [ep for ep in build_endpoints(ids) if ep[0] in slowest]
        if not endpoints:
            print("No matching endpoints found - run --mode before again.")
            return
        print(f"Re-benchmarking top {args.top} slowest endpoints:")
        for endpoint in endpoints:
            print(f"  {endpoint[0]}")
        run_mode("after", ids, n_requests=args.n, endpoints_override=endpoints)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
