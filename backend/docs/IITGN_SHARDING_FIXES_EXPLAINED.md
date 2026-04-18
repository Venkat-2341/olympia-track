# IITGN Sharding Fixes Explained

This note explains the sharding-related fixes more intuitively, with code.

The core idea is:

- The IITGN deployment is **not** the same as the local "three database names on one MySQL server" setup.
- In IITGN, we have **three MySQL instances on three ports**:
  - shard 0 -> `Stava` on `3307`
  - shard 1 -> `Stava` on `3308`
  - shard 2 -> `Stava` on `3309`
- So any code that assumes:
  - "different shard = different database name", or
  - "one DB name implies one shard", or
  - "auth DB is always `olympia_auth`"
  
  can behave incorrectly on the real deployment.

---

## 1. Demo Insert Flow: What Was Going Wrong

Relevant files:

- `backend/app/services/iitgn_shard_router.py`
- `backend/shard_api_demo.py`

### The mental model

When a new member is inserted, two things must happen:

1. the actual `Member` row must be written to the correct shard
2. `member_directory` on shard 0 must be updated so the system knows where that member lives

Those two writes are logically tied together.

If step 1 succeeds but step 2 fails, the system becomes inconsistent:

- the shard has the member
- `member_directory` does not

That is exactly the kind of drift we want to avoid.

### Before

The old flow inserted into the shard first, committed it, and only then updated the directory:

```python
def insert_member(member: dict) -> dict:
    shard = shard_for_member(member["member_id"])
    conn = connect(shard)
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            INSERT INTO Member
                (MemberID, Name, Image, Age, Email, ContactNumber, Gender, Role, JoinDate)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (...),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()

    sync_member_directory(member, shard.shard_id)
    return {"shard_id": shard.shard_id, "port": shard.port}
```

And the directory sync used this pattern:

```python
cursor.execute(
    """
    INSERT INTO member_directory (member_id, shard_id, name, role, email)
    VALUES (%s, %s, %s, %s, %s)
    ON DUPLICATE KEY UPDATE
        shard_id = VALUES(shard_id),
        name = VALUES(name),
        role = VALUES(role),
        email = VALUES(email)
    """,
    (member["member_id"], shard_id, member["name"], member["role"], member["email"]),
)
```

### Why that was dangerous

There were **two separate problems** here.

#### Problem A: No compensating rollback

If the `Member` insert succeeded but `member_directory` failed, the code had already committed the shard write.

So the system could end up in this bad state:

```text
Member row exists on shard 1
member_directory row does not exist
```

That means later code that depends on the directory can no longer reason correctly about routing.

#### Problem B: `ON DUPLICATE KEY UPDATE` could update the wrong logical member

`member_directory` has both:

- `member_id` as a primary key
- `email` as a unique key

So this statement:

```sql
INSERT INTO member_directory (member_id, shard_id, name, role, email)
VALUES (130, 1, 'Realtime Route', 'Player', 'realtime.route.stava@iitgn.ac.in')
ON DUPLICATE KEY UPDATE ...
```

does **not** mean "update member 130 if it exists".

It means:

- try to insert a new row
- if **any unique key** conflicts, update the existing row that caused the conflict

So if `email='realtime.route.stava@iitgn.ac.in'` already belonged to `member_id = 18`, MySQL could do this:

- keep the row for `member_id = 18`
- overwrite its `shard_id`, `name`, `role`, `email`
- never create a row for `member_id = 130`

That is the subtle bug.

So after the old code, you could get:

```text
MemberID 130 exists on a shard
member_directory still has only MemberID 18
the MemberID 18 directory row may now contain the newer values
```

This matches the kind of live inconsistency we saw on `Stava`.

### Now

The fix has two parts.

First, the insert flow now tracks whether the shard write succeeded and deletes it if directory sync fails:

```python
def _delete_member_from_shard(shard: Shard, member_id: int) -> None:
    conn = connect(shard)
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("DELETE FROM Member WHERE MemberID = %s", (member_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def insert_member(member: dict) -> dict:
    shard = shard_for_member(member["member_id"])
    conn = connect(shard)
    cursor = conn.cursor(dictionary=True)
    inserted_member = False
    try:
        cursor.execute("INSERT INTO Member ...", (...))
        conn.commit()
        inserted_member = True
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()

    try:
        sync_member_directory(member, shard.shard_id)
    except Exception:
        if inserted_member:
            _delete_member_from_shard(shard, member["member_id"])
        raise
```

Second, directory sync is now explicitly keyed by `member_id`:

```python
cursor.execute(
    "SELECT member_id FROM member_directory WHERE member_id = %s",
    (member["member_id"],),
)
existing = cursor.fetchone()

if existing:
    cursor.execute(
        """
        UPDATE member_directory
        SET shard_id = %s,
            name = %s,
            role = %s,
            email = %s
        WHERE member_id = %s
        """,
        (shard_id, member["name"], member["role"], member["email"], member["member_id"]),
    )
else:
    cursor.execute(
        """
        INSERT INTO member_directory (member_id, shard_id, name, role, email)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (member["member_id"], shard_id, member["name"], member["role"], member["email"]),
    )
```

### Why this is safer

Now the behavior is:

- if the directory row for this `member_id` exists, update **that exact row**
- otherwise insert a new row
- if directory sync fails, remove the already-inserted shard row

So the system no longer leaves behind half-completed demo inserts.

---

## 2. Config Defaults: Why `TEAM_DB` and `AUTH_DB_NAME` Matter

Relevant file:

- `backend/app/config.py`

### Before

The app defaulted to the local course-project layout:

```python
AUTH_DB_NAME = os.getenv("AUTH_DB_NAME", "olympia_auth")
TRACK_META_DB = os.getenv("TRACK_META_DB", "olympia_track")

TRACK_SHARD_DBS = [
    database.strip()
    for database in os.getenv(
        "TRACK_SHARD_DBS",
        "olympia_track_shard_0,olympia_track_shard_1,olympia_track_shard_2",
    ).split(",")
    if database.strip()
]
```

That is fine for a local topology like:

```text
olympia_auth
olympia_track
olympia_track_shard_0
olympia_track_shard_1
olympia_track_shard_2
```

But the IITGN topology is different:

```text
auth/meta/shard0 database name: Stava
shard1 database name:          Stava
shard2 database name:          Stava
ports distinguish the shards
```

So if someone only set `TEAM_DB=Stava` or only partially followed the IITGN setup, the app could still default auth to:

```text
olympia_auth
```

which does not match the provided deployment.

### Now

The config derives saner defaults from `TEAM_DB`:

```python
TEAM_DB_NAME = os.getenv("TEAM_DB", "").strip() or None
DEFAULT_TRACK_META_DB = TEAM_DB_NAME or "olympia_track"
DEFAULT_TRACK_SHARD_DBS = (
    ",".join([TEAM_DB_NAME] * 3)
    if TEAM_DB_NAME
    else "olympia_track_shard_0,olympia_track_shard_1,olympia_track_shard_2"
)

AUTH_DB_NAME = os.getenv("AUTH_DB_NAME", TEAM_DB_NAME or "olympia_auth")
TRACK_META_DB = os.getenv("TRACK_META_DB", DEFAULT_TRACK_META_DB)
```

### Intuition

Think of `TEAM_DB` as saying:

> "My deployment is team-scoped; the DB name is the same logical name everywhere."

Once that is true, it is much safer for the app to assume:

- auth probably lives in `TEAM_DB`
- metadata probably lives in `TEAM_DB`
- shard DB names may all be `TEAM_DB`
- ports are what separate the shards

That matches IITGN much better.

### Important note

The app was already **port-aware** through `SHARD_PORTS`.

The problem was not "the app cannot use ports".

The problem was:

- some defaults still assumed the old local DB names
- so a partially configured IITGN setup could break in non-obvious ways

---

## 3. Benchmark Harness: Why `Stava,Stava,Stava` Broke the Old Design

Relevant file:

- `backend/benchmark/benchmark.py`

### Before

The benchmark code connected like this:

```python
DB_CONFIG = {
    "host": os.getenv("DB_HOST", "127.0.0.1"),
    "user": os.getenv("DB_USER", "olympia_app"),
    "password": os.getenv("DB_PASSWORD", "olympia_pass"),
    "port": int(os.getenv("DB_PORT", "3306")),
}


def connect_db(database: str):
    return mysql.connector.connect(**DB_CONFIG, database=database)
```

And it cached connections using only the database name:

```python
def execute_workload(workload: list[dict]) -> None:
    conns: dict[str, mysql.connector.MySQLConnection] = {}
    cursors: dict[str, mysql.connector.cursor.MySQLCursor] = {}
    try:
        for item in workload:
            db_name = item["db"]
            if db_name not in conns:
                conns[db_name] = connect_db(db_name)
                cursors[db_name] = conns[db_name].cursor(dictionary=True)
            cursor = cursors[db_name]
            cursor.execute(item["sql"], item.get("params", ()))
```

The SQL workloads were also built mainly around DB names:

```python
"GET /api/members [admin]": [
    {"db": db_name, "label": f"{db_name}.Member fanout", "sql": "SELECT * FROM Member ORDER BY MemberID"}
    for db_name in TRACK_SHARD_DBS
]
```

### Why that fails on IITGN

In IITGN mode:

```python
TRACK_SHARD_DBS = ["Stava", "Stava", "Stava"]
SHARD_PORTS = [3307, 3308, 3309]
```

So if you key everything by `db_name`, then all three shards look identical:

```text
"Stava"
"Stava"
"Stava"
```

That means the harness can accidentally treat:

- shard 0
- shard 1
- shard 2

as if they were the **same target**.

And because `connect_db()` used the single default `DB_PORT`, the benchmark could end up hitting only one port.

So a "fan-out benchmark" could appear to run successfully while actually measuring only shard 0.

### Now

The benchmark now models a target as `(db, port)`, not just `db`.

It introduced explicit helpers:

```python
def meta_target() -> dict:
    return {"db": TRACK_META_DB, "port": DB_PORT}


def auth_target() -> dict:
    return {"db": AUTH_DB_NAME, "port": DB_PORT}


def shard_target(shard_id: int) -> dict:
    return {"db": TRACK_SHARD_DBS[shard_id], "port": SHARD_PORTS[shard_id], "shard_id": shard_id}
```

The connection cache is now keyed correctly:

```python
conns: dict[tuple[str, int], mysql.connector.MySQLConnection] = {}
...
db_name = item["db"]
port = item.get("port", DB_PORT)
target_key = (db_name, port)
if target_key not in conns:
    conns[target_key] = connect_db(db_name, port=port)
```

And fan-out workloads now explicitly name the port:

```python
"GET /api/members [admin]": [
    {
        **shard_target(shard_id),
        "label": f"shard_{shard_id}.Member fanout",
        "sql": "SELECT * FROM Member ORDER BY MemberID",
    }
    for shard_id in range(len(TRACK_SHARD_DBS))
]
```

### Intuition

Before, the benchmark asked:

> "Which database should I query?"

Now it asks:

> "Which exact physical endpoint should I query?"

That is the right question for the IITGN setup.

---

## 4. Load-Test Helpers and Verifier: What Assumptions Were Wrong

Relevant files:

- `backend/loadtest/config.py`
- `backend/loadtest/helpers.py`
- `backend/loadtest/verify.py`
- `backend/loadtest/test_acid.py`
- `backend/loadtest/test_failure.py`

### 4.1 Before: shard access was database-name-only

The helper layer originally did this:

```python
def get_db(database: str = DB_TRACK):
    conn = mysql.connector.connect(
        host=DB_HOST, port=DB_PORT, user=DB_USER,
        password=DB_PASSWORD, database=database,
    )
    return conn, conn.cursor(dictionary=True)


def get_shard_db(member_id: int | None = None, *, shard_id: int | None = None):
    return get_db(shard_db_name(member_id, shard_id=shard_id))
```

That means:

- shard selection chose a database name
- but **not** a shard port

So in IITGN mode, all "shard" reads could still go to the same port.

### Now: shard access includes the port

```python
def get_db(database: str = DB_TRACK, *, port: int | None = None):
    conn = mysql.connector.connect(
        host=DB_HOST, port=port or DB_PORT, user=DB_USER,
        password=DB_PASSWORD, database=database,
    )
    return conn, conn.cursor(dictionary=True)


def shard_port(shard_id: int) -> int:
    return SHARD_PORTS[shard_id]


def get_shard_db(member_id: int | None = None, *, shard_id: int | None = None):
    if shard_id is None:
        if member_id is None:
            raise ValueError("member_id or shard_id is required")
        shard_id = compute_shard_id(member_id)
    return get_db(
        shard_db_name(member_id, shard_id=shard_id),
        port=shard_port(shard_id),
    )
```

### Intuition

Before, helper code treated "shard 1" as:

```text
database = Stava
```

Now it treats "shard 1" as:

```text
database = Stava
port = 3308
```

That is the crucial difference.

---

### 4.2 Before: the verifier used a local-topology assumption for one check

The old `check_no_orphan_member_rows()` did this:

```python
auth_conn, auth_cur = get_db(DB_AUTH)
auth_cur.execute("SELECT member_id FROM users WHERE member_id IS NOT NULL")
user_member_ids = {row["member_id"] for row in auth_cur.fetchall()}

shard_member_ids = {row["MemberID"] for row in fetch_all_shard_rows("Member", columns="MemberID")}
orphans = sorted(shard_member_ids - user_member_ids)
```

That sounds reasonable at first, but it is testing the wrong thing.

It assumes:

> every `Member` row should have a corresponding `users` row

That is not a valid invariant for this project.

Why?

Because not every member is guaranteed to have a login account.

A member can be legitimate application data even if there is no auth user for them.

So that check could label perfectly valid members as "orphans".

### Now: it checks directory coverage instead

```python
meta_conn, meta_cur = get_db(DB_TRACK)
meta_cur.execute("SELECT member_id FROM member_directory")
directory_ids = {row["member_id"] for row in meta_cur.fetchall()}

shard_member_ids = {row["MemberID"] for row in fetch_all_shard_rows("Member", columns="MemberID")}
orphans = sorted(shard_member_ids - directory_ids)
```

This is the right invariant:

> every physical shard `Member` row should be represented in the routing directory

That directly tests sharding correctness.

### Intuition

`users` answers:

> who can log in?

`member_directory` answers:

> where does this member live in the shard topology?

For sharding verification, the second question is the important one.

---

### 4.3 Before: the verifier could falsely fail in IITGN mode

The helper `no_runtime_tables_in_meta()` was meant for the local cutover model:

```python
SELECT table_name
FROM information_schema.tables
WHERE table_schema = %s
  AND table_name IN ('Member', 'TeamMember', 'PerformanceLog', 'MedicalRecord', 'EquipmentIssue')
```

That makes sense locally, where:

- `olympia_track` is metadata only
- shard tables live in separate DBs like `olympia_track_shard_0`

But in IITGN mode:

- shard 0 uses database name `Stava`
- metadata also uses database name `Stava`
- the separation is by **instance/port**, not by DB name

So asking:

> "Does the metadata DB schema contain `Member`?"

is not a useful test there, because shard 0 and metadata intentionally share the same DB name on different MySQL instances.

### Now

The helper detects that topology and skips that local-only cutover assumption:

```python
if len(set(DB_TRACK_SHARDS)) == 1 and DB_TRACK_SHARDS[0] == DB_TRACK and len(set(SHARD_PORTS)) > 1:
    # In the IITGN topology, shard 0 and the metadata DB intentionally share
    # the same database name on different MySQL instances.
    return []
```

### Intuition

This is really:

> "Do not apply the local 'meta DB must not contain runtime tables' rule to a deployment where the DB name is reused across instances."

---

### 4.4 The failure and ACID tests also had to become port-aware

One example is `test_connection_kill()`.

Before, it only monitored one port:

```python
conn = mysql.connector.connect(
    host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
)
```

Now it monitors all relevant ports:

```python
for port in sorted({DB_PORT, *SHARD_PORTS}):
    conn = mysql.connector.connect(
        host=DB_HOST, port=port, user=DB_USER, password=DB_PASSWORD,
    )
    monitor_connections.append((conn, conn.cursor(dictionary=True)))
```

That matters because in IITGN mode a "failure simulation" that only interacts with `3307` is not actually exercising the full shard topology.

Another example is the isolation test.

Before, it used a local cross-database assumption:

```python
conn = mysql.connector.connect(
    host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
    database="olympia_track",
)
```

Now it connects directly to the correct shard:

```python
shard_id = compute_shard_id(player_mid)
conn = mysql.connector.connect(
    host=DB_HOST,
    port=shard_port(shard_id),
    user=DB_USER,
    password=DB_PASSWORD,
    database=shard_db_name(player_mid),
)
```

So the test now matches the real deployment shape.

---

## 5. `migrate_to_member_shards.py`: Why It Should Not Run on IITGN

Relevant file:

- `backend/sql/migrate_to_member_shards.py`

### What this script was designed for

This script is a **local migration tool** for the project’s original sharding transition:

- source monolith in one DB
- destination shards in other DBs
- optional archive cutover

That is a valid local workflow when you own the whole MySQL server layout.

### Why that does not match the IITGN environment

The IITGN setup is already a deployed shard topology:

- three live MySQL instances
- same DB name reused across shards
- shared team environment
- no "create/drop my own `olympia_track_*` databases" workflow

So this script is conceptually the wrong tool there.

Even if it did not immediately error, its mental model would be wrong.

### Now

The script explicitly detects that shape:

```python
SHARD_PORTS = [
    int(part.strip())
    for part in os.getenv(
        "SHARD_PORTS",
        ",".join([str(DB_CONFIG["port"])] * max(len(SHARD_DBS), 3)),
    ).split(",")
    if part.strip()
]

MULTI_INSTANCE_SAME_DB_TOPOLOGY = (
    len(set(SHARD_DBS)) == 1 and len(set(SHARD_PORTS)) == len(SHARD_DBS)
)
```

and exits early:

```python
if MULTI_INSTANCE_SAME_DB_TOPOLOGY:
    raise SystemExit(
        "migrate_to_member_shards.py is the local monolith-to-shards migration tool. "
        "Do not run it against the IITGN multi-instance topology where shard 0/meta/auth all use the same "
        "database name on different MySQL ports."
    )
```

### Intuition

This is basically a safety rail saying:

> "This script is for building a local sharded world from a monolith. IITGN already gave us the sharded world."

---

## 6. How the Live `Stava` Drift Fits This Story

During verification, these live issues showed up:

- `MemberID 130` exists on a shard but is missing from `member_directory`
- `member_directory.member_id = 18` points to the wrong shard
- `equipment_issue_locator.issue_id = 21` points to shard 1 while the actual `EquipmentIssue` row is on shard 0

### The likely interpretation

The first two are very consistent with the old demo upsert bug:

1. insert a new member row on a shard
2. attempt to sync directory using `INSERT ... ON DUPLICATE KEY UPDATE`
3. conflict happens on `email`
4. old row gets updated
5. new `member_id` never gets its own directory row

That is why the old behavior was dangerous even though it looked compact and convenient.

For the `equipment_issue_locator` mismatch, the shape is similar:

- a routing/metadata record points to one shard
- the actual row lives on another

That means the data plane and the control plane drifted apart.

I am being careful here:

- the *shape* of the problem matches the old bug pattern
- but saying that one bug definitely caused every live inconsistency would still be an inference

---

## 7. Short Summary

### Before

- demo inserts could leave behind committed shard rows without correct directory metadata
- `member_directory` upserts could accidentally update the wrong logical member because of `email` uniqueness
- config defaults still leaned toward the local multi-database layout
- benchmark/load-test tooling often treated shard identity as "database name only"
- migration tooling looked runnable in a deployment where it should not be used

### Now

- demo insert flow is defensive and rolls back if directory sync fails
- directory sync is anchored to `member_id`
- config is safer for the IITGN `Stava` topology
- benchmark and verifier logic identify shards by `(db name, port)`
- load tests and helpers now speak the real physical topology
- migration script refuses to run in the wrong environment

### The biggest conceptual lesson

In the local course-project topology, **database name** was enough to identify a shard.

In the IITGN topology, **database name + port** is the real shard identity.

That one shift explains most of the fixes.

---

## 8. Live Cleanup Outcome

After the analysis above, the remaining live `Stava` drift was repaired on `2026-04-17`.

### What was cleaned up

- `member_directory.member_id = 18` was corrected from `shard_id = 1` to `shard_id = 0`
- orphan `MemberID 130` was removed from shard 1 instead of being added to `member_directory`
- `EquipmentIssue.issue_id = 21` was inserted onto shard 1 and removed from shard 0

### Why `MemberID 130` was deleted instead of backfilled

At first glance it looked like this row only needed a missing `member_directory` entry.

But the live row used the same email as `MemberID 18`:

```text
realtime.route.stava@iitgn.ac.in
```

And `member_directory` enforces:

```sql
PRIMARY KEY (member_id)
UNIQUE KEY email (email)
```

So there was no clean way to represent both `18` and `130` in metadata without inventing a new email in shared demo data.

Since `130` also had:

- no auth row
- no `TeamMember` rows
- no `PerformanceLog` rows
- no `MedicalRecord` rows
- no `EquipmentIssue` rows

it matched the exact pattern of an orphaned half-write from the old demo flow. Deleting it was the most faithful repair.

### Final verification result

After the cleanup, the verifier reported:

```text
11/11 checks passed.
```
