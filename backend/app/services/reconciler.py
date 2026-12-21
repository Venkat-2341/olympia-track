"""Cross-node consistency checker / repairer (anti-entropy).

Compares what the primary believes (directory, locators, shard map) with what
the shards actually hold, and optionally repairs drift:

* ``misplaced``          shard row whose bucket is owned by another shard
* ``orphan_members``     Member row with no ``member_directory`` entry
* ``missing_members``    directory entry whose Member row is missing
* ``stale_directory``    directory entry pointing at the wrong shard
* ``dangling_locators``  locator whose shard row is gone
* ``missing_locators``   shard child row with no locator
* ``stale_locators``     locator pointing at the wrong shard
"""

from __future__ import annotations

import json

from app.config import TRACK_META_DB
from app.database import meta_cursor, shard_cursor
from app.services.sharding import parallel_map, shard_ids
from app.services.topology import SHARD_MAP, bucket_of

M = TRACK_META_DB

CHILDREN = [
    ("PerformanceLog", "LogID", "performance_log_locator", "log_id"),
    ("MedicalRecord", "RecordID", "medical_record_locator", "record_id"),
    ("EquipmentIssue", "IssueID", "equipment_issue_locator", "issue_id"),
]


def _shard_inventory(shard_id: int) -> dict:
    with shard_cursor(shard_id) as (_, db):
        db.execute("SELECT MemberID FROM Member")
        members = {row["MemberID"] for row in db.fetchall()}
        children = {}
        for table, pk, _, _ in CHILDREN:
            db.execute(f"SELECT {pk} AS id, MemberID FROM {table}")
            children[table] = {row["id"]: row["MemberID"] for row in db.fetchall()}
    return {"members": members, "children": children}


def check(repair: bool = False) -> dict:
    bucket_owner = SHARD_MAP.snapshot(force=True)["buckets"]
    nodes = sorted(set(shard_ids()) | set(bucket_owner.values()))
    inventory = parallel_map(_shard_inventory, nodes)

    with meta_cursor() as (_, db):
        db.execute(f"SELECT member_id, shard_id FROM {M}.member_directory")
        directory = {row["member_id"]: row["shard_id"] for row in db.fetchall()}
        locators = {}
        for table, _, locator, col in CHILDREN:
            db.execute(f"SELECT {col} AS id, member_id, shard_id FROM {M}.{locator}")
            locators[table] = {row["id"]: row for row in db.fetchall()}

    issues: dict[str, list] = {k: [] for k in (
        "misplaced", "orphan_members", "missing_members", "stale_directory",
        "dangling_locators", "missing_locators", "stale_locators",
    )}

    member_location: dict[int, list[int]] = {}
    for shard_id, inv in inventory.items():
        for member_id in inv["members"]:
            member_location.setdefault(member_id, []).append(shard_id)
            owner = bucket_owner[bucket_of(member_id)]
            if owner != shard_id:
                issues["misplaced"].append({"member_id": member_id, "on": shard_id, "owner": owner})
            if member_id not in directory:
                issues["orphan_members"].append({"member_id": member_id, "shard_id": shard_id})

    for member_id, shard_id in directory.items():
        owner = bucket_owner[bucket_of(member_id)]
        if owner not in member_location.get(member_id, []):
            issues["missing_members"].append({"member_id": member_id, "owner": owner})
        if shard_id != owner:
            issues["stale_directory"].append({"member_id": member_id, "recorded": shard_id, "owner": owner})

    for table, _, locator_table, col in CHILDREN:
        present: dict[int, int] = {}
        for shard_id, inv in inventory.items():
            for rid, member_id in inv["children"][table].items():
                if bucket_owner[bucket_of(member_id)] == shard_id:
                    present[rid] = shard_id
        for rid, loc in locators[table].items():
            if rid not in present:
                issues["dangling_locators"].append({"table": locator_table, "id": rid})
            elif loc["shard_id"] != present[rid]:
                issues["stale_locators"].append({"table": locator_table, "id": rid, "recorded": loc["shard_id"], "actual": present[rid]})
        for rid, shard_id in present.items():
            if rid not in locators[table]:
                member_id = inventory[shard_id]["children"][table][rid]
                issues["missing_locators"].append({"table": locator_table, "col": col, "id": rid, "member_id": member_id, "shard_id": shard_id})

    repaired = _repair(issues) if repair else None
    total = sum(len(v) for v in issues.values())
    return {
        "consistent": total == 0,
        "issue_count": total,
        "issues": {k: v[:50] for k, v in issues.items()},
        "counts": {k: len(v) for k, v in issues.items()},
        "members_checked": len(directory),
        "repaired": repaired,
    }


def _repair(issues: dict) -> dict:
    done = {k: 0 for k in issues}
    # Misplaced copies whose owner already has the row are leftovers of an
    # interrupted move: drop them. Otherwise leave for manual review.
    for item in issues["misplaced"]:
        with shard_cursor(item["owner"]) as (_, db):
            db.execute("SELECT 1 AS ok FROM Member WHERE MemberID = %s", (item["member_id"],))
            owner_has = db.fetchone() is not None
        if owner_has:
            with shard_cursor(item["on"]) as (_, db):
                db.execute("DELETE FROM Member WHERE MemberID = %s", (item["member_id"],))
            done["misplaced"] += 1
    # Orphans are the residue of a crashed create saga -> compensate, but
    # never touch a member whose create saga is still in flight.
    with meta_cursor() as (_, db):
        db.execute(f"SELECT payload FROM {M}.saga_log WHERE status IN ('STARTED', 'COMPENSATING')")
        in_flight = {json.loads(r["payload"]).get("member_id") for r in db.fetchall()}
    for item in issues["orphan_members"]:
        if item["member_id"] in in_flight:
            continue
        with shard_cursor(item["shard_id"]) as (_, db):
            db.execute("DELETE FROM Member WHERE MemberID = %s", (item["member_id"],))
        done["orphan_members"] += 1
    with meta_cursor() as (_, db):
        for item in issues["stale_directory"]:
            db.execute(f"UPDATE {M}.member_directory SET shard_id = %s WHERE member_id = %s", (item["owner"], item["member_id"]))
            done["stale_directory"] += 1
        for item in issues["dangling_locators"]:
            col = {"performance_log_locator": "log_id", "medical_record_locator": "record_id", "equipment_issue_locator": "issue_id"}[item["table"]]
            db.execute(f"DELETE FROM {M}.{item['table']} WHERE {col} = %s", (item["id"],))
            done["dangling_locators"] += 1
        for item in issues["stale_locators"]:
            col = {"performance_log_locator": "log_id", "medical_record_locator": "record_id", "equipment_issue_locator": "issue_id"}[item["table"]]
            db.execute(f"UPDATE {M}.{item['table']} SET shard_id = %s WHERE {col} = %s", (item["actual"], item["id"]))
            done["stale_locators"] += 1
        for item in issues["missing_locators"]:
            db.execute(
                f"INSERT IGNORE INTO {M}.{item['table']} ({item['col']}, member_id, shard_id) VALUES (%s, %s, %s)",
                (item["id"], item["member_id"], item["shard_id"]),
            )
            done["missing_locators"] += 1
    return done
