"""Bounded Locust stress test with shard-aware ACID correctness checks."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import (
    BASE_URL,
    DB_AUTH,
    DB_TRACK,
    LOAD_PROFILES,
    STRESS_FAILURE_THRESHOLD,
    STRESS_MAX_USERS,
    STRESS_P95_THRESHOLD,
    STRESS_STEP_DURATION,
    STRESS_STEP_USERS,
)
from helpers import (
    add_member_to_team,
    admin_session,
    close_db,
    coach_session,
    count_rows_across_shards,
    create_test_equipment,
    create_test_member_payload,
    create_test_team,
    create_test_tournament,
    fetch_all_shard_rows,
    get_coach_member_id,
    get_db,
    total_active_equipment_issued,
)


def _banner(title):
    print(f"\n{'='*60}\n  {title}\n{'='*60}")


def _duration_seconds(duration: str) -> float:
    total = 0
    current = ""
    units = {"s": 1, "m": 60, "h": 3600}
    for ch in duration.strip():
        if ch.isdigit() or ch == ".":
            current += ch
            continue
        if ch not in units or not current:
            raise ValueError(f"Unsupported duration string: {duration}")
        total += float(current) * units[ch]
        current = ""
    if current:
        total += float(current)
    return total


def _aggregate_p95(histogram: dict[float, int], total_requests: int) -> float:
    if total_requests <= 0:
        return 0.0
    threshold = math.ceil(total_requests * 0.95)
    running = 0
    for latency in sorted(histogram):
        running += histogram[latency]
        if running >= threshold:
            return latency
    return max(histogram, default=0.0)


def _run_locust(*, users: int, spawn_rate: int, duration: str, csv_prefix: Path, html_report: Path) -> dict:
    python_exe = os.environ.get("TEST_PYTHON") or sys.executable
    cmd = [
        python_exe,
        "-m",
        "locust",
        "-f",
        "loadtest/locustfile.py",
        "--headless",
        "-u",
        str(users),
        "-r",
        str(spawn_rate),
        "-t",
        duration,
        "--host",
        BASE_URL,
        "--only-summary",
        "--json",
        "--skip-log-setup",
        "--exit-code-on-error",
        "0",
        "--csv",
        str(csv_prefix),
        "--html",
        str(html_report),
    ]
    print(f"  Running Locust against {BASE_URL} (users={users}, spawn_rate={spawn_rate}, duration={duration})...")
    proc = subprocess.run(
        cmd,
        cwd=Path(__file__).resolve().parents[1],
        text=True,
        capture_output=True,
        env={**os.environ, "PYTHONWARNINGS": "ignore::DeprecationWarning"},
        timeout=int(_duration_seconds(duration) + 90),
    )
    if proc.returncode != 0:
        return {"passed": False, "error": proc.stderr.strip() or proc.stdout.strip()}
    try:
        stats = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return {"passed": False, "error": f"Could not parse Locust JSON output: {exc}"}

    total_requests = 0
    total_failures = 0
    total_response_time = 0.0
    histogram: dict[float, int] = {}
    for row in stats:
        total_requests += row.get("num_requests", 0)
        total_failures += row.get("num_failures", 0)
        total_response_time += row.get("total_response_time", 0.0)
        for latency, count in row.get("response_times", {}).items():
            histogram[float(latency)] = histogram.get(float(latency), 0) + count

    duration_seconds = _duration_seconds(duration)
    failure_rate = (100.0 * total_failures / total_requests) if total_requests else 0.0
    mean_response_ms = (total_response_time / total_requests) if total_requests else 0.0
    p95_ms = _aggregate_p95(histogram, total_requests)
    requests_per_sec = (total_requests / duration_seconds) if duration_seconds else 0.0
    return {
        "total_requests": total_requests,
        "failure_rate": round(failure_rate, 2),
        "mean_response_ms": round(mean_response_ms, 2),
        "p95_ms": round(p95_ms, 2),
        "requests_per_sec": round(requests_per_sec, 2),
        "html_report": str(html_report),
    }


def _setup_stress_fixtures() -> dict:
    admin = admin_session()
    coach = coach_session()
    coach_mid = get_coach_member_id(coach)

    equip_id = create_test_equipment(admin, total_qty=10_000)
    tournament_id = create_test_tournament(admin)
    payload = create_test_member_payload("Player")
    response = admin.post(f"{BASE_URL}/api/members", json=payload)
    response.raise_for_status()
    player_id = response.json()["data"]["member_id"]
    team_id = create_test_team(admin, coach_mid)
    add_member_to_team(admin, team_id, player_id)

    fixtures = {
        "equip_id": equip_id,
        "tourney_id": tournament_id,
        "team_id": team_id,
        "player_id": player_id,
    }
    os.environ["STRESS_EQUIP_ID"] = str(equip_id)
    os.environ["STRESS_TOURNAMENT_ID"] = str(tournament_id)
    os.environ["STRESS_TEAM_ID"] = str(team_id)
    os.environ["STRESS_PLAYER_ID"] = str(player_id)
    print(
        f"  [Fixtures] equip_id={equip_id}, tourney_id={tournament_id}, "
        f"team_id={team_id}, player_id={player_id}"
    )
    return fixtures


def _verify_stress_correctness(fixtures: dict) -> dict:
    checks: dict[str, bool] = {}
    equip_id = fixtures["equip_id"]
    tournament_id = fixtures["tourney_id"]

    conn, cur = get_db(DB_TRACK)
    cur.execute("SELECT TotalQuantity FROM Equipment WHERE EquipmentID = %s", (equip_id,))
    equipment = cur.fetchone()
    issued = total_active_equipment_issued(equip_id)
    checks["equipment_issued_lte_total"] = equipment is not None and issued <= equipment["TotalQuantity"]
    print(
        f"  Equipment: issued={issued}, total={equipment['TotalQuantity'] if equipment else 'missing'} "
        f"-> {'OK' if checks['equipment_issued_lte_total'] else 'VIOLATED'}"
    )

    cur.execute(
        """
        SELECT TeamID, COUNT(*) AS cnt
        FROM TournamentRegistration
        WHERE TournamentID = %s
        GROUP BY TeamID HAVING cnt > 1
        """,
        (tournament_id,),
    )
    dup_regs = cur.fetchall()
    checks["no_duplicate_registrations"] = len(dup_regs) == 0
    print(f"  Duplicate registrations for tourney {tournament_id}: {len(dup_regs)} -> {'OK' if not dup_regs else 'VIOLATED'}")

    cur.execute("SELECT COUNT(*) AS cnt FROM Equipment WHERE TotalQuantity < 0")
    neg_equip = cur.fetchone()["cnt"]
    neg_issues = count_rows_across_shards("EquipmentIssue", "Quantity < 0")
    checks["no_negative_quantities"] = (neg_equip == 0 and neg_issues == 0)
    print(f"  Negative quantities - equipment={neg_equip}, issues={neg_issues} -> {'OK' if checks['no_negative_quantities'] else 'VIOLATED'}")
    close_db(conn, cur)

    conn2, cur2 = get_db(DB_AUTH)
    cur2.execute("SELECT member_id FROM users WHERE member_id IS NOT NULL")
    auth_member_ids = {row["member_id"] for row in cur2.fetchall()}
    close_db(conn2, cur2)
    shard_member_ids = {row["MemberID"] for row in fetch_all_shard_rows("Member", columns="MemberID")}
    orphans = len([member_id for member_id in auth_member_ids if member_id not in shard_member_ids])
    checks["no_orphan_members"] = orphans == 0
    print(f"  Orphan Member rows: {orphans} -> {'OK' if orphans == 0 else 'VIOLATED'}")

    all_passed = all(checks.values())
    print(f"  [{'PASS' if all_passed else 'FAIL'}] ACID correctness after stress")
    return checks


def run_stress_test() -> list[dict]:
    results_dir = Path(__file__).resolve().parent / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    _banner("Setting up shared stress fixtures")
    fixtures = _setup_stress_fixtures()
    all_results: list[dict] = []

    for profile in LOAD_PROFILES:
        name = profile["name"]
        _banner(f"ST-1 [{name}]: Load Profile Test")
        tag = name.lower()
        csv_prefix = results_dir / f"locust_{tag}"
        html_report = results_dir / f"locust_report_{tag}.html"
        metrics = _run_locust(
            users=profile["users"],
            spawn_rate=profile["spawn_rate"],
            duration=profile["duration"],
            csv_prefix=csv_prefix,
            html_report=html_report,
        )

        max_fail = profile["max_failure_rate"]
        max_p95 = profile["max_p95_ms"]
        perf_passed = "error" not in metrics and metrics["failure_rate"] <= max_fail and metrics["p95_ms"] <= max_p95

        _banner(f"ST-1 [{name}]: ACID Correctness Check")
        correctness = _verify_stress_correctness(fixtures)
        correctness_passed = all(correctness.values())
        passed = perf_passed and correctness_passed

        result = {
            "test": f"ST-1 [{name}]: Load Profile Test",
            "profile": name,
            "passed": passed,
            "correctness_passed": correctness_passed,
            "correctness": correctness,
            **{k: v for k, v in metrics.items() if k not in ("passed",)},
        }
        if "error" not in metrics:
            print(
                f"  Metrics: requests={metrics['total_requests']}, failure_rate={metrics['failure_rate']:.2f}%, "
                f"mean={metrics['mean_response_ms']:.2f}ms, p95={metrics['p95_ms']:.2f}ms, "
                f"rps={metrics['requests_per_sec']:.2f}"
            )
            print(f"  Thresholds: failure_rate<={max_fail:.2f}%, p95<={max_p95:.2f}ms")
        print(f"  [{'PASS' if passed else 'FAIL'}] ST-1 [{name}]")
        all_results.append(result)

    return all_results


def run_breaking_point_test() -> dict:
    _banner("ST-2: Ramp to Breaking Point")
    results_dir = Path(__file__).resolve().parent / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    equip_id_env = os.environ.get("STRESS_EQUIP_ID", "")
    if equip_id_env:
        fixtures = {
            "equip_id": int(os.environ["STRESS_EQUIP_ID"]),
            "tourney_id": int(os.environ["STRESS_TOURNAMENT_ID"]),
            "team_id": int(os.environ["STRESS_TEAM_ID"]),
            "player_id": int(os.environ["STRESS_PLAYER_ID"]),
        }
        print(f"  [Fixtures] Reusing existing fixtures: {fixtures}")
    else:
        _banner("Setting up shared stress fixtures")
        fixtures = _setup_stress_fixtures()

    steps: list[dict] = []
    current_users = STRESS_STEP_USERS
    breaking_point: int | None = None

    while current_users <= STRESS_MAX_USERS:
        print(f"\n  --- Step: {current_users} users for {STRESS_STEP_DURATION} ---")
        tag = f"ramp_{current_users}"
        csv_prefix = results_dir / f"locust_{tag}"
        html_report = results_dir / f"locust_report_{tag}.html"
        metrics = _run_locust(
            users=current_users,
            spawn_rate=current_users,
            duration=STRESS_STEP_DURATION,
            csv_prefix=csv_prefix,
            html_report=html_report,
        )
        step_info = {"users": current_users, **metrics}

        if "error" in metrics:
            print(f"  [BROKE] Locust errored at {current_users} users")
            step_info["status"] = "error"
            step_info["correctness"] = {}
            step_info["correctness_passed"] = False
            steps.append(step_info)
            breaking_point = current_users
            break

        print(
            f"  Metrics: failure_rate={metrics['failure_rate']:.2f}%, "
            f"p95={metrics['p95_ms']:.2f}ms, rps={metrics['requests_per_sec']:.2f}"
        )

        correctness = _verify_stress_correctness(fixtures)
        correctness_passed = all(correctness.values())
        step_info["correctness"] = correctness
        step_info["correctness_passed"] = correctness_passed

        exceeded_failure = metrics["failure_rate"] > STRESS_FAILURE_THRESHOLD
        exceeded_p95 = metrics["p95_ms"] > STRESS_P95_THRESHOLD
        if exceeded_failure or exceeded_p95 or not correctness_passed:
            reasons = []
            if exceeded_failure:
                reasons.append(f"failure_rate {metrics['failure_rate']:.2f}% > {STRESS_FAILURE_THRESHOLD}%")
            if exceeded_p95:
                reasons.append(f"p95 {metrics['p95_ms']:.2f}ms > {STRESS_P95_THRESHOLD}ms")
            if not correctness_passed:
                failed = [key for key, value in correctness.items() if not value]
                reasons.append(f"ACID violation: {failed}")
            print(f"  [BROKE] Breaking point at {current_users} users: {', '.join(reasons)}")
            step_info["status"] = "breaking_point"
            steps.append(step_info)
            breaking_point = current_users
            break

        step_info["status"] = "ok"
        steps.append(step_info)
        current_users += STRESS_STEP_USERS

    if breaking_point is None:
        print(f"  System sustained all steps up to {STRESS_MAX_USERS} users without breaking.")

    result = {
        "test": "ST-2: Ramp to Breaking Point",
        "passed": True,
        "breaking_point": breaking_point,
        "max_sustained": steps[-1]["users"] if steps else 0,
        "steps": steps,
    }
    print(f"  Breaking point: {breaking_point or 'not reached (max sustained)'}")
    print("  [DONE] ST-2: Ramp to Breaking Point")
    return result
