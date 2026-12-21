"""Post-test shard-aware database consistency checker."""

from __future__ import annotations

import sys

from helpers import (
    compute_shard_id,
    DB_AUTH,
    DB_TRACK,
    active_issue_row_count,
    close_db,
    count_rows_across_shards,
    duplicate_ids_across_shards,
    fetch_all_shard_rows,
    get_db,
    no_runtime_tables_in_meta,
    total_active_equipment_issued,
)


def _check(label: str, ok: bool, detail: str = ""):
    status = "PASS" if ok else "FAIL"
    msg = f"  [{status}] {label}"
    if detail:
        msg += f"  ({detail})"
    print(msg)
    return ok


def check_equipment_invariant() -> bool:
    conn, cur = get_db(DB_TRACK)
    cur.execute("SELECT EquipmentID, EquipmentName, TotalQuantity FROM Equipment")
    rows = cur.fetchall()
    close_db(conn, cur)
    violations = []
    for row in rows:
        issued = total_active_equipment_issued(row["EquipmentID"])
        if issued > row["TotalQuantity"]:
            violations.append(row["EquipmentID"])
    return _check(
        "Equipment: issued <= total across shards",
        len(violations) == 0,
        f"{len(violations)} violation(s)" if violations else "",
    )


def check_no_duplicate_registrations() -> bool:
    conn, cur = get_db(DB_TRACK)
    cur.execute(
        """
        SELECT TournamentID, TeamID, COUNT(*) AS cnt
        FROM TournamentRegistration
        GROUP BY TournamentID, TeamID
        HAVING cnt > 1
        """
    )
    dupes = cur.fetchall()
    close_db(conn, cur)
    return _check(
        "Registration: no duplicates",
        len(dupes) == 0,
        f"{len(dupes)} duplicate(s)" if dupes else "",
    )


def check_no_duplicate_member_ids() -> bool:
    dupes = duplicate_ids_across_shards("Member", "MemberID")
    return _check(
        "Members: no duplicate IDs across shards",
        len(dupes) == 0,
        f"{len(dupes)} duplicate(s)" if dupes else "",
    )


def check_no_duplicate_child_ids() -> bool:
    results = []
    for table, id_col in (
        ("PerformanceLog", "LogID"),
        ("MedicalRecord", "RecordID"),
        ("EquipmentIssue", "IssueID"),
    ):
        dupes = duplicate_ids_across_shards(table, id_col)
        results.append((table, len(dupes) == 0, len(dupes)))
    ok = all(item[1] for item in results)
    detail = ", ".join(f"{table}={count}" for table, _, count in results)
    return _check("Shard IDs: no duplicate child IDs across shards", ok, detail)


def check_cross_db_consistency() -> bool:
    auth_conn, auth_cur = get_db(DB_AUTH)
    auth_cur.execute("SELECT user_id, username, member_id FROM users WHERE member_id IS NOT NULL")
    users = auth_cur.fetchall()
    close_db(auth_conn, auth_cur)

    meta_conn, meta_cur = get_db(DB_TRACK)
    meta_cur.execute("SELECT member_id FROM member_directory")
    directory_ids = {row["member_id"] for row in meta_cur.fetchall()}
    close_db(meta_conn, meta_cur)

    shard_ids = {row["MemberID"] for row in fetch_all_shard_rows("Member", columns="MemberID")}
    missing = [user["member_id"] for user in users if user["member_id"] not in shard_ids or user["member_id"] not in directory_ids]
    return _check(
        "Cross-DB: every auth user resolves to directory + shard member",
        len(missing) == 0,
        f"{len(missing)} orphan(s)" if missing else "",
    )


def check_no_negative_quantities() -> bool:
    conn, cur = get_db(DB_TRACK)
    cur.execute("SELECT COUNT(*) AS cnt FROM Equipment WHERE TotalQuantity < 0")
    neg_equip = cur.fetchone()["cnt"]
    close_db(conn, cur)
    neg_issue = count_rows_across_shards("EquipmentIssue", "Quantity < 0")
    return _check(
        "No negative quantities",
        neg_equip == 0 and neg_issue == 0,
        f"equipment={neg_equip}, issues={neg_issue}",
    )


def check_no_orphan_member_rows() -> bool:
    meta_conn, meta_cur = get_db(DB_TRACK)
    meta_cur.execute("SELECT member_id FROM member_directory")
    directory_ids = {row["member_id"] for row in meta_cur.fetchall()}
    close_db(meta_conn, meta_cur)
    shard_member_ids = {row["MemberID"] for row in fetch_all_shard_rows("Member", columns="MemberID")}
    orphans = sorted(shard_member_ids - directory_ids)
    return _check(
        "Directory coverage: every shard Member row has member_directory entry",
        len(orphans) == 0,
        f"{len(orphans)} orphan(s): {orphans[:5]}" if orphans else "",
    )


def check_correct_shard_placement() -> bool:
    violations = []
    for table, id_col in (
        ("Member", "MemberID"),
        ("TeamMember", None),
        ("PerformanceLog", "LogID"),
        ("MedicalRecord", "RecordID"),
        ("EquipmentIssue", "IssueID"),
    ):
        for row in fetch_all_shard_rows(table, columns="*"):
            expected = compute_shard_id(row["MemberID"])
            if row["_shard_id"] != expected:
                record = row[id_col] if id_col else f"{row['TeamID']},{row['MemberID']}"
                violations.append(f"{table}:{record}")
    return _check(
        "Shard placement: every member-owned row is on the shard its bucket maps to",
        len(violations) == 0,
        f"{len(violations)} mismatch(es)" if violations else "",
    )


def check_locator_integrity() -> bool:
    meta_conn, meta_cur = get_db(DB_TRACK)
    issues = []
    try:
        for locator_table, locator_id_col, shard_table, shard_id_col in (
            ("performance_log_locator", "log_id", "PerformanceLog", "LogID"),
            ("medical_record_locator", "record_id", "MedicalRecord", "RecordID"),
            ("equipment_issue_locator", "issue_id", "EquipmentIssue", "IssueID"),
        ):
            meta_cur.execute(f"SELECT * FROM {locator_table}")
            for row in meta_cur.fetchall():
                candidates = [
                    candidate
                    for candidate in fetch_all_shard_rows(
                        shard_table,
                        columns=f"{shard_id_col}, MemberID",
                    )
                    if candidate[shard_id_col] == row[locator_id_col] and candidate["MemberID"] == row["member_id"]
                ]
                if len(candidates) != 1 or candidates[0]["_shard_id"] != row["shard_id"]:
                    issues.append(f"{locator_table}:{row[locator_id_col]}")
    finally:
        close_db(meta_conn, meta_cur)
    return _check(
        "Locator tables: every locator points to exactly one shard row",
        len(issues) == 0,
        f"{len(issues)} mismatch(es)" if issues else "",
    )


def check_directory_integrity() -> bool:
    meta_conn, meta_cur = get_db(DB_TRACK)
    meta_cur.execute("SELECT * FROM member_directory")
    directory_rows = meta_cur.fetchall()
    close_db(meta_conn, meta_cur)
    shard_members = {row["MemberID"]: row for row in fetch_all_shard_rows("Member", columns="MemberID, Name, Role, Email")}
    issues = []
    for row in directory_rows:
        member = shard_members.get(row["member_id"])
        if not member:
            issues.append(f"missing:{row['member_id']}")
            continue
        if row["shard_id"] != member["_shard_id"]:
            issues.append(f"shard:{row['member_id']}")
        if row["name"] != member["Name"] or row["role"] != member["Role"] or row["email"] != member["Email"]:
            issues.append(f"values:{row['member_id']}")
    return _check(
        "Directory: every member_directory row matches a shard member",
        len(issues) == 0,
        f"{len(issues)} mismatch(es)" if issues else "",
    )


def check_meta_runtime_tables_removed() -> bool:
    leftovers = no_runtime_tables_in_meta()
    return _check(
        "Cutover safety: no sharded runtime tables remain in meta DB",
        len(leftovers) == 0,
        f"leftover={leftovers}" if leftovers else "",
    )


def run_all_checks() -> dict:
    print("\n=== Database Consistency Verification ===\n")
    results = {
        "equipment_invariant": check_equipment_invariant(),
        "no_duplicate_registrations": check_no_duplicate_registrations(),
        "no_duplicate_member_ids": check_no_duplicate_member_ids(),
        "no_duplicate_child_ids": check_no_duplicate_child_ids(),
        "cross_db_consistency": check_cross_db_consistency(),
        "no_negative_quantities": check_no_negative_quantities(),
        "no_orphan_members": check_no_orphan_member_rows(),
        "correct_shard_placement": check_correct_shard_placement(),
        "locator_integrity": check_locator_integrity(),
        "directory_integrity": check_directory_integrity(),
        "meta_runtime_tables_removed": check_meta_runtime_tables_removed(),
    }
    total = len(results)
    passed = sum(results.values())
    print(f"\n  {passed}/{total} checks passed.\n")
    return results


if __name__ == "__main__":
    results = run_all_checks()
    sys.exit(0 if all(results.values()) else 1)
