# Assignment 4 Learning Guide

This is a code-first learning document for Assignment 4: sharding of the developed application.

It is intentionally focused on the work from commit `32fd51da2aa3980b13d37fcfa2f6ff6fd03dfb7f` onward, because that is where the project stops being "a sports management app" and becomes "a sharded sports management app."

The goal here is not just to say what changed. The goal is to help you understand:

- what problem each new piece of code is solving
- why that problem appears in a sharded design
- how the implementation maps back to the assignment requirements

If you browse old history, remember that before commit `ee72eb1`, this backend mostly lived under `Module_B/`. After that, it was moved under `backend/`.

---

## 0. How To Use This Guide

Read this guide in two passes.

First pass:

- read the headings and the "Why this exists" notes
- build the mental model of the architecture

Second pass:

- look at the code snippets
- then open the referenced files and read the full function around that snippet

That second pass is where the project starts to feel understandable instead of just "large."

---

## 1. What The Assignment Actually Demands

From the assignment PDF, the core technical pipeline is:

1. choose a shard key
2. partition data across at least three simulated shards
3. modify application logic so queries route correctly
4. analyze scalability and trade-offs

The assignment also says you must verify:

- correct partitioning
- correct query routing
- no data loss or duplication
- a clear discussion of consistency, availability, and partition tolerance

So if you want to judge whether this repo "does Assignment 4," these are the questions to keep asking.

---

## 2. What Existed Before The Sharding Work

Before the sharding commits, the project already had:

- FastAPI routes for members, teams, events, tournaments, equipment, medical, and performance
- auth and role checks
- validation helpers
- audit logging
- a monolithic SQL schema, still visible in `Olympia.sql`

That older code matters, but mainly as the baseline.

Assignment 4 is not about inventing new features. It is about preserving existing features after the storage model changes from one runtime database to multiple shards.

So the right mental model is:

- old code gave the app its business features
- new code teaches those features how to live on sharded data

---

## 3. The Big Design Choice

## 3.1 Shard Key

The chosen shard key is `MemberID`.

You can see the routing rule in the shared sharding service:

```python
def compute_shard_id(member_id: int) -> int:
    return member_id % SHARD_COUNT
```

File:

- `backend/app/services/sharding.py`

### Why this exists

Every sharded system needs one deterministic rule that answers:

"Given this record, which shard owns it?"

Without that rule, every lookup becomes expensive or ambiguous.

### Why `MemberID` is a good fit for the assignment

The PDF says the shard key should be:

- high-cardinality
- query-aligned
- stable

`MemberID` matches all three:

- High-cardinality: every member gets a unique ID, so the space of values grows naturally.
- Query-aligned: most of the newly sharded tables are member-owned tables.
- Stable: a member ID does not change after creation.

### Why hash-based partitioning was chosen

The assignment allows range-based, hash-based, or directory-based partitioning.

This repo chooses hash-based partitioning:

```python
return member_id % SHARD_COUNT
```

That choice solves two problems at once:

- even-ish distribution for sequential IDs
- constant-time routing when `member_id` is already known

### Assignment mapping

This is the answer to:

- SubTask 1: shard key selection
- SubTask 1: partitioning strategy choice and justification

---

## 4. The Sharded Data Model

The first major step after commit `32fd51d` is the SQL schema redesign.

## 4.1 Simulated Shards

The project simulates three shards as three separate MySQL databases:

```sql
CREATE DATABASE IF NOT EXISTS olympia_track_shard_0;
CREATE DATABASE IF NOT EXISTS olympia_track_shard_1;
CREATE DATABASE IF NOT EXISTS olympia_track_shard_2;
```

File:

- `backend/sql/00_admin_prereqs.sql`

It also keeps:

- `olympia_track` as the metadata/global DB
- `olympia_track_legacy` as the archive for old monolithic runtime tables

### Why this exists

The assignment explicitly allows:

- Dockerized shard instances, or
- multiple databases on one server

This project uses the second option.

That means the repo satisfies the assignment requirement without needing true multi-host deployment.

### Assignment mapping

This is part of:

- SubTask 2: create at least three simulated shard tables/nodes

---

## 4.2 Which Tables Stay Global And Which Tables Move

One of the most important design decisions in a sharded system is not just "what is the shard key?" but also:

"Which tables should actually be partitioned, and which should stay global?"

In `backend/sql/02_project_tables.sql`, the project splits the schema into two categories.

Global tables stay in `olympia_track`:

- `Sport`
- `Venue`
- `Tournament`
- `Event`
- `Participation`
- `Equipment`
- `PracticeSession`
- metadata tables

Member-owned tables are sharded:

- `Member`
- `TeamMember`
- `PerformanceLog`
- `MedicalRecord`
- `EquipmentIssue`

### Why this exists

If the project had sharded everything, lots of simple global coordination logic would become much harder:

- event management
- tournament management
- global equipment inventory
- team headers

Instead, the design shards only the tables that are naturally anchored to one member.

That is why this is called a broad member-centric sharding design in `backend/docs/ARCHITECTURE.md`.

### Assignment mapping

This is part of:

- SubTask 2: implement data partitioning

It also supports:

- SubTask 3: query routing

because keeping some tables global makes cross-shard joins manageable.

---

## 4.3 Metadata Tables: The Hidden Backbone Of The Design

The most important new metadata tables are created here:

```sql
CREATE TABLE member_directory (
    member_id INT PRIMARY KEY,
    shard_id  INT NOT NULL,
    name      VARCHAR(100) NOT NULL,
    role      ENUM('Player','Coach','Admin') NOT NULL,
    email     VARCHAR(100) NOT NULL UNIQUE,
    CHECK (shard_id BETWEEN 0 AND 2)
);

CREATE TABLE performance_log_locator (
    log_id    INT PRIMARY KEY,
    member_id INT NOT NULL,
    shard_id  INT NOT NULL,
    CHECK (shard_id BETWEEN 0 AND 2)
);

CREATE TABLE medical_record_locator (
    record_id INT PRIMARY KEY,
    member_id INT NOT NULL,
    shard_id  INT NOT NULL,
    CHECK (shard_id BETWEEN 0 AND 2)
);

CREATE TABLE equipment_issue_locator (
    issue_id  INT PRIMARY KEY,
    member_id INT NOT NULL,
    shard_id  INT NOT NULL,
    CHECK (shard_id BETWEEN 0 AND 2)
);

CREATE TABLE id_counters (
    entity_name VARCHAR(50) PRIMARY KEY,
    next_id     INT NOT NULL CHECK (next_id >= 1)
);
```

File:

- `backend/sql/02_project_tables.sql`

### Why this exists

Once the data is no longer in one runtime table, the app loses some old conveniences.

In a monolithic DB:

- `SELECT * FROM PerformanceLog WHERE LogID = ?` was enough

In a sharded DB:

- `LogID` alone does not tell you which shard to query

So the system adds locator tables.

#### `member_directory`

This solves:

- "Where does member `X` live?"
- "What basic member identity do I need without fanning out to all shards?"

#### locator tables

These solve:

- "Given `log_id` or `record_id` or `issue_id`, which shard owns the row?"

#### `id_counters`

This solves:

- "How do we prevent duplicate IDs across shards?"

### Why this matters for learning

These tables are easy to overlook because they are not user-facing. But they are the reason the rest of the routing layer can exist.

If you understand these metadata tables, the router code becomes much easier to read.

### Assignment mapping

These tables support:

- SubTask 2: safe partitioning
- SubTask 3: correct lookup and insert routing

---

## 4.4 The Actual Shard Tables

Each shard gets its own copy of the member-owned tables.

Example:

```sql
USE olympia_track_shard_0;

CREATE TABLE Member (
    MemberID      INT PRIMARY KEY,
    Name          VARCHAR(100) NOT NULL,
    Image         VARCHAR(255),
    Age           INT NOT NULL CHECK (Age > 0),
    Email         VARCHAR(100) NOT NULL UNIQUE,
    ContactNumber VARCHAR(20) NOT NULL,
    Gender        ENUM('M','F','O') NOT NULL,
    Role          ENUM('Player','Coach','Admin') NOT NULL,
    JoinDate      DATE NOT NULL
);

CREATE TABLE TeamMember (
    TeamID    INT NOT NULL,
    MemberID  INT NOT NULL,
    JoinDate  DATE NOT NULL,
    Position  VARCHAR(30),
    IsCaptain BOOLEAN DEFAULT FALSE,
    PRIMARY KEY (TeamID, MemberID),
    FOREIGN KEY (MemberID) REFERENCES Member(MemberID)
        ON DELETE CASCADE ON UPDATE CASCADE
);
```

Then shard 1 and shard 2 copy the same structure using `CREATE TABLE ... LIKE`.

### Why this exists

This is the physical implementation of logical partitioning.

The app does not merely "tag rows with shard IDs" inside one table. It actually places rows into separate databases, which is closer to how horizontal sharding works in practice.

### Assignment mapping

This is the core of:

- SubTask 2: implement data partitioning across simulated shards

---

## 4.5 Seed Data That Demonstrates The Rule

The bootstrap SQL shows the partitioning rule in concrete form.

Example member rows:

```sql
INSERT INTO olympia_track_shard_0.Member VALUES
(3,  'Rohan Das', ...),
(6,  'Kavya Iyer', ...),
(9,  'Siddharth Nair', ...);

INSERT INTO olympia_track_shard_1.Member VALUES
(1,  'Aarav Sharma', ...),
(4,  'Priya Singh', ...),
(7,  'Vikash Yadav', ...);

INSERT INTO olympia_track_shard_2.Member VALUES
(2,  'Meera Patel', ...),
(5,  'Arjun Mehta', ...),
(8,  'Ananya Joshi', ...);
```

### Why this exists

This is not just test data. It teaches you the rule visually:

- IDs congruent to `0 mod 3` go to shard 0
- IDs congruent to `1 mod 3` go to shard 1
- IDs congruent to `2 mod 3` go to shard 2

When you later read the router code, you can mentally verify whether it is targeting the correct shard.

### Assignment mapping

This supports:

- SubTask 2: ensure each shard contains only its designated subset

---

## 4.6 Bootstrapping The Metadata From Existing Rows

The SQL also builds locator and directory tables from the seeded shard data:

```sql
INSERT INTO member_directory (member_id, shard_id, name, role, email)
SELECT MemberID, 0, Name, Role, Email FROM olympia_track_shard_0.Member
UNION ALL
SELECT MemberID, 1, Name, Role, Email FROM olympia_track_shard_1.Member
UNION ALL
SELECT MemberID, 2, Name, Role, Email FROM olympia_track_shard_2.Member;

INSERT INTO performance_log_locator (log_id, member_id, shard_id)
SELECT LogID, MemberID, 0 FROM olympia_track_shard_0.PerformanceLog
UNION ALL
SELECT LogID, MemberID, 1 FROM olympia_track_shard_1.PerformanceLog
UNION ALL
SELECT LogID, MemberID, 2 FROM olympia_track_shard_2.PerformanceLog;
```

### Why this exists

After sharding, the runtime rows are fragmented across multiple databases, but the router still needs a global map.

These statements create that map.

### What problem it solves

Without `member_directory`:

- the app would have to fan out across all shards just to find one member's home shard

Without locators:

- update/delete by child ID would require checking every shard

So these metadata tables are an optimization and a correctness layer at the same time.

---

## 5. Migration: Moving From Monolith To Shards

The most assignment-specific file in the entire repo is:

- `backend/sql/migrate_to_member_shards.py`

This is the real migration script, not just static bootstrap SQL.

## 5.1 The Routing Rule Inside The Migration

```python
def shard_id_for(member_id: int) -> int:
    return member_id % len(SHARD_DBS)
```

### Why this exists

The migration script must use the exact same rule as the runtime router.

If migration used one rule and the API used another, data would be placed on one shard and searched on another. That would be catastrophic.

This is a good example of why sharding rules should be centralized and simple.

---

## 5.2 The Core Copy Loop

Here is the heart of the migration:

```python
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
```

And for child tables:

```python
for row in rows:
    shard_id = shard_id_for(row["MemberID"])
    shard_cursors[shard_id].execute(insert_sql, row)
    meta_cur.execute(
        f"INSERT INTO {locator_table} ({locator_id_column}, member_id, shard_id) VALUES (%s, %s, %s)",
        (row[columns[0]], row["MemberID"], shard_id),
    )
```

### What this is doing

For each source row:

1. compute the owner shard from `MemberID`
2. insert the actual row into that shard
3. insert routing metadata into the central metadata DB

### Why this exists

Sharding is not only "copy the row somewhere else."

It is also:

- preserve discoverability
- preserve lookup-by-ID behavior
- preserve the ability to create future IDs safely

That is why the migration writes both runtime data and routing metadata.

### Assignment mapping

This directly satisfies:

- SubTask 2: migrate existing data into the appropriate shards
- SubTask 2: ensure each shard contains only its designated subset

---

## 5.3 Seeding Future ID Allocation

At the end of migration:

```python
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
```

### Why this exists

Migration is not complete if the old rows are copied but future inserts are broken.

The system needs to know the next safe global ID for every sharded entity.

This code solves that by reading the maximum existing ID and storing the next value centrally.

### What problem it prevents

Without this step:

- a new `LogID` on shard 0 could collide with an existing `LogID` on shard 2
- locator tables would no longer uniquely identify records

---

## 5.4 Verification After Migration

The verification pass is one of the strongest parts of the design:

```python
if not archived and combined != source_counts[table]:
    raise RuntimeError(
        f"Count mismatch for {table}: source={source_counts[table]} combined_shards={combined}"
    )

if row[id_col] in seen_ids:
    raise RuntimeError(f"Duplicate {id_col} {row[id_col]} found across shards for {table}")

if shard_id_for(row["MemberID"]) != SHARD_DBS.index(shard_db):
    raise RuntimeError(
        f"Incorrect shard placement for {table} {row[id_col]} / member {row['MemberID']}"
    )
```

Later it also verifies:

- `member_directory`
- locator tables
- post-archive cutover safety

### Why this exists

The assignment explicitly says you must verify:

- no loss
- no duplication
- correct partitioning

This script turns those report requirements into executable checks.

That is much stronger than simply claiming "the migration worked."

### Assignment mapping

This is the answer to:

- SubTask 2: verify no records are lost or duplicated
- "What to Verify" section in the PDF

---

## 5.5 Archive Cutover

After migration and verification, the script archives the old runtime tables:

```python
rename_pairs = ", ".join(
    f"{fq(META_DB, table)} TO {fq(LEGACY_DB, f'{table}_legacy')}" for table in SHARDED_TABLES
)
cur.execute(f"RENAME TABLE {rename_pairs}")
```

### Why this exists

This solves an easy-to-miss problem:

If the old monolithic tables remain in `olympia_track`, developers might accidentally keep reading from them. Then the app would appear to work while silently bypassing the shards.

Moving them into `olympia_track_legacy` forces the runtime app to use the new topology.

### Why this matters for learning

This is a good example of "designing for correctness, not just functionality."

The migration is not considered complete until the old path is hard to use accidentally.

---

## 6. Runtime Routing: How The App Talks To Shards

The SQL layout solves storage. The next problem is:

"How does the running FastAPI app know where to query?"

The answer is spread across:

- `backend/app/config.py`
- `backend/app/database.py`
- `backend/app/services/sharding.py`

## 6.1 Configuring The Topology

In `backend/app/config.py`, the new environment variables define the topology:

- `TRACK_SHARD_DBS`
- `SHARD_COUNT`
- `SHARD_DEBUG`
- `DB_CONFIG_SHARDS`

### Why this exists

In a monolithic app, DB config is just:

- host
- port
- user
- password
- one database name

In a sharded app, topology itself becomes configuration.

The code needs to know:

- how many shards exist
- what each shard database is called
- whether routing should be exposed in debug headers

This is the first runtime place where sharding becomes visible.

---

## 6.2 One Connection Pool Per Role

`backend/app/database.py` creates separate pools:

```python
def get_meta_pool():
    ...
    _meta_pool = mysql.connector.pooling.MySQLConnectionPool(
        pool_name="olympia_track_meta_pool",
        pool_size=META_DB_POOL_SIZE,
        **DB_CONFIG_META,
    )

def get_shard_pool(shard_id: int):
    ...
    _shard_pools[shard_id] = mysql.connector.pooling.MySQLConnectionPool(
        pool_name=f"olympia_track_shard_{shard_id}_pool",
        pool_size=SHARD_DB_POOL_SIZE,
        **DB_CONFIG_SHARDS[shard_id],
    )
```

### Why this exists

Once the storage is split, the app cannot treat all database traffic the same way.

Some queries should go to:

- auth DB
- metadata DB
- exactly one shard

Separate pools make that possible cleanly.

### What problem it solves

Without this separation:

- shard-specific traffic would be mixed with metadata traffic
- routing logic would be messy and fragile

It also sets the stage for scaling, because each shard can now have its own connection usage pattern.

---

## 6.3 API Context For Trigger Safety

Also in `backend/app/database.py`:

```python
def apply_api_context(cursor) -> None:
    if _api_secret:
        cursor.execute("SET @api_context = %s", (_api_secret,))
```

### Why this exists

The tamper-detection triggers need a way to distinguish:

- legitimate writes coming from the API
- direct writes done manually in the database

So every DB cursor opened by the app sets an agreed-upon session variable.

### Why this matters here

This is not the core sharding mechanism, but it is important because sharding multiplies the number of runtime tables. The old protection mechanism had to be made shard-aware too.

---

## 6.4 Cross-DB Transactions For Mixed Writes

One subtle addition is:

```python
def get_cross_db():
    """Single-connection cursor for auth + metadata + shard writes on one MySQL server.

    Default DB: olympia_auth, so auth tables can remain unqualified.
    Metadata/shard tables should be referenced with fully qualified names.
    """
    conn = get_auth_pool().get_connection()
    yield from _yield_cursor(conn)
```

### Why this exists

Some operations now touch more than one database.

For example, creating a member touches:

- auth DB: `users`
- metadata DB: `member_directory`
- one shard DB: `Member`

The app needs a way to coordinate those writes together.

### What problem it solves

Without `get_cross_db()`, the app could insert the shard member row successfully and then fail before creating the auth user, leaving orphaned data.

This is one of the first places where sharding creates a consistency problem that did not exist before.

---

## 6.5 Health Check For The Full Topology

The health path now uses:

```python
def ping_track_topology() -> dict[str, str]:
    statuses = {DB_CONFIG_META["database"]: "ok"}
    ping_database(get_meta_pool())
    for shard_id in range(len(DB_CONFIG_SHARDS)):
        ping_database(get_shard_pool(shard_id))
        statuses[get_shard_db_name(shard_id)] = "ok"
    return statuses
```

### Why this exists

A monolithic app only asks "is the database up?"

A sharded app has to ask:

- is metadata DB up?
- is shard 0 up?
- is shard 1 up?
- is shard 2 up?

This directly supports the assignment's availability discussion, because it makes the topology visible.

---

## 7. The Shared Sharding Service

The most important runtime file for understanding sharding behavior is:

- `backend/app/services/sharding.py`

This file is worth studying carefully because it is where routing patterns are standardized.

## 7.1 The Smallest Possible Routing Primitive

```python
def compute_shard_id(member_id: int) -> int:
    return member_id % SHARD_COUNT
```

This is simple on purpose.

### Why this exists

Good sharding logic should be deterministic and easy to reproduce:

- in SQL migration
- in API routes
- in tests
- in benchmark tools

The moment this rule becomes complicated or inconsistent, everything else becomes harder.

---

## 7.2 Single-Shard Helpers

```python
def query_shard_all(shard_id: int, sql: str, params: tuple = ()) -> list[dict]:
    with shard_cursor(shard_id) as (_, db):
        db.execute(sql, params)
        return db.fetchall()

def query_shard_one(shard_id: int, sql: str, params: tuple = ()) -> dict | None:
    with shard_cursor(shard_id) as (_, db):
        db.execute(sql, params)
        return db.fetchone()
```

### Why this exists

Many requests already know the target shard.

Examples:

- "show medical records for member 13"
- "show performance logs for member 7"

In those cases, the right answer is not to fan out. It is to hit exactly one shard.

These helpers encode that pattern.

### Assignment mapping

This solves:

- SubTask 3: lookup queries and single-key routing

---

## 7.3 Fan-Out Helpers

```python
def fanout_rows(sql: str, params: tuple = (), shard_subset: Optional[Iterable[int]] = None) -> list[dict]:
    rows: list[dict] = []
    for shard_id in shard_subset or shard_ids():
        rows.extend(query_shard_all(shard_id, sql, params))
    return rows
```

### Why this exists

Not every request can be routed to one shard.

Examples:

- "list all members" for an admin
- "show team roster" when team members may be spread across shards
- "show all active equipment issues"

That means the app needs a standard way to:

1. query many shards
2. gather rows
3. merge and sort them later

### Why this is important

This helper is where the assignment's "range queries / query each shard and merge the results" idea appears in runtime code.

---

## 7.4 Grouping IDs By Shard

```python
def group_member_ids_by_shard(member_ids: Iterable[int]) -> dict[int, list[int]]:
    grouped: dict[int, list[int]] = defaultdict(list)
    seen: set[int] = set()
    for member_id in member_ids:
        if member_id in seen:
            continue
        seen.add(member_id)
        grouped[compute_shard_id(member_id)].append(member_id)
    return dict(grouped)
```

### Why this exists

This is an optimization that matters a lot.

Imagine a coach manages players on only two shards. Without grouping:

- the app might still fan out to all three shards

With grouping:

- the app queries only the shards that could possibly contain those members

### What problem it solves

This reduces unnecessary fan-out.

It is a nice example of using the shard key not only for correctness, but also for efficiency.

---

## 7.5 Locator Lookups

```python
def locator_lookup(track_db, table_name: str, id_column: str, value: int) -> dict | None:
    track_db.execute(
        f"SELECT * FROM {table_name} WHERE {id_column} = %s",
        (value,),
    )
    return track_db.fetchone()
```

### Why this exists

Some API requests do not start with `member_id`.

They start with:

- `log_id`
- `record_id`
- `issue_id`

At that point the app cannot compute the shard from the URL alone.

So it first consults a locator table in the metadata DB, then jumps to the owning shard.

### Assignment mapping

This is a direct solution for:

- SubTask 3: route lookup queries to the correct shard

---

## 7.6 Aggregating Cross-Shard Equipment State

```python
def active_equipment_issue_totals() -> dict[int, int]:
    totals: dict[int, int] = defaultdict(int)
    sql = """
        SELECT EquipmentID, SUM(Quantity) AS issued
        FROM EquipmentIssue
        WHERE ReturnDate IS NULL
        GROUP BY EquipmentID
    """
    for row in fanout_rows(sql):
        totals[row["EquipmentID"]] += int(row["issued"] or 0)
    return dict(totals)
```

### Why this exists

`Equipment` is global, but `EquipmentIssue` is sharded.

So "How many footballs are currently issued?" can no longer be answered from one table.

The app must aggregate active issue counts across all shards.

### What problem it solves

This preserves a global business invariant in a sharded world:

- total issued quantity must never exceed total stock

This is one of the clearest examples of cross-shard logic introduced by sharding.

---

## 8. Router Patterns: How The API Actually Uses The Shards

Now that the helpers exist, the routers become much easier to understand.

The key thing to notice is that the routers mostly reuse a small set of patterns:

- direct routing by `member_id`
- locator-based routing by child ID
- fan-out for admin/global views

## 8.1 Members Router

File:

- `backend/app/routers/members.py`

### Pattern A: compute the shard from `member_id`

```python
def _member_table(member_id: int) -> str:
    return f"{TRACK_SHARD_DBS[compute_shard_id(member_id)]}.Member"
```

### Why this exists

Any write to the `Member` table must land in the correct physical database.

This helper turns the logical idea "member 13 belongs to shard 1" into an actual fully qualified table name.

---

### Pattern B: member-owned reads stay on one shard

```python
def _member_performance_rows(member_id: int) -> list[dict]:
    shard_id = compute_shard_id(member_id)
    rows = query_shard_all(
        shard_id,
        f"""
        SELECT pl.*, s.SportName
        FROM PerformanceLog pl
        JOIN {meta_table("Sport")} s ON pl.SportID = s.SportID
        WHERE pl.MemberID = %s
        ORDER BY pl.RecordDate DESC
        """,
        (member_id,),
    )
```

### Why this exists

This is the ideal sharded read:

- the request has `member_id`
- the shard is computed immediately
- only one shard is hit

### Why it matches the assignment

This is the cleanest example of:

- SubTask 3: route single-key lookups to the correct shard

---

### Pattern C: admin list fans out

```python
def list_members(...):
    ...
    attach_debug_headers(request, fanout=range(len(TRACK_SHARD_DBS)))
    rows = list_members_for_role(current_user["role"])
```

### Why this exists

An admin member list is global by nature.

No single shard can answer "list all members."

So the app must:

1. query all shards
2. merge results
3. return a logically unified response

This is exactly the assignment's multi-shard routing case.

---

### Pattern D: cross-DB member creation

```python
member_id = allocate_global_id(cross_db, "MemberID", requested_id=member_id)
shard_id = compute_shard_id(member_id)

cross_db.execute(
    f"""
    INSERT INTO {_member_table(member_id)}
        (MemberID, Name, Image, Age, Email, ContactNumber, Gender, Role, JoinDate)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
    """,
    (...),
)

cross_db.execute(
    "INSERT INTO users (username, password_hash, role, member_id) VALUES (%s, %s, %s, %s)",
    (...),
)

cross_db.execute(
    f"""
    INSERT INTO {TRACK_META_DB}.member_directory
        (member_id, shard_id, name, role, email)
    VALUES (%s, %s, %s, %s, %s)
    """,
    (...),
)
```

### Why this exists

Creating a member now means creating:

- the runtime row on one shard
- the auth user
- the routing metadata

This is much more complex than pre-sharding creation.

### What problem it solves

It ensures that a new member is:

- stored on the right shard
- visible to auth
- discoverable by the routing layer

### Assignment mapping

This directly answers:

- SubTask 3: insert operations must go to the correct shard

---

## 8.2 Performance Router

File:

- `backend/app/routers/performance.py`

This file is one of the best examples of all three routing styles.

### Pattern A: list queries change behavior by scope

```python
def _list_logs(member_ids: Optional[list[int]] = None) -> list[dict]:
    ...
    if member_ids is None:
        rows = fanout_rows(sql)
    elif member_ids:
        for shard_id, shard_member_ids in group_member_ids_by_shard(member_ids).items():
            rows.extend(
                fanout_rows(
                    sql + f" WHERE pl.MemberID IN ({placeholders(shard_member_ids)})",
                    tuple(shard_member_ids),
                    shard_subset=[shard_id],
                )
            )
```

### Why this exists

Different users need different scopes:

- admin: all logs across all shards
- coach: logs only for managed players
- player: logs only for self

This function makes the routing match the scope instead of using one blunt strategy for every case.

### What problem it solves

It avoids unnecessary full fan-out for coach/player flows.

That is both a correctness improvement and a scalability improvement.

---

### Pattern B: insert with direct routing and locator write

```python
require_member(body.member_id)
shard_id = compute_shard_id(body.member_id)
log_id = allocate_global_id(track_db, "LogID", requested_id=log_id)

track_db.execute(
    f"""
    INSERT INTO {_performance_table(shard_id)}
        (LogID, MemberID, SportID, MetricName, MetricValue, RecordDate)
    VALUES (%s, %s, %s, %s, %s, %s)
    """,
    (...),
)
track_db.execute(
    f"""
    INSERT INTO {TRACK_META_DB}.{PERFORMANCE_LOCATOR_TABLE} (log_id, member_id, shard_id)
    VALUES (%s, %s, %s)
    """,
    (log_id, body.member_id, shard_id),
)
```

### Why this exists

This is the canonical sharded insert flow:

1. validate owner member
2. compute target shard
3. allocate globally unique ID
4. insert real row into shard
5. insert locator metadata into global DB

### Why it matters

If step 5 were skipped, later lookup by `log_id` would become expensive or impossible.

So locator maintenance is not optional bookkeeping. It is part of the write path itself.

---

### Pattern C: update/delete by locator

```python
locator = require_locator(track_db, PERFORMANCE_LOCATOR_TABLE, "log_id", log_id, "Log not found")
attach_debug_headers(request, target=locator["shard_id"])

track_db.execute(
    f"UPDATE {_performance_table(locator['shard_id'])} SET {set_clause} WHERE LogID = %s",
    list(fields.values()) + [log_id],
)
```

### Why this exists

The request gives `log_id`, not `member_id`.

So the app:

1. asks the locator table where the row lives
2. jumps directly to that shard
3. performs the update there

### Assignment mapping

This is exactly:

- SubTask 3: lookup queries routed to the right shard

---

## 8.3 Medical Router

File:

- `backend/app/routers/medical.py`

This file mirrors the performance router closely, which is a good thing. Consistent routing patterns make the system easier to reason about.

### Record lookup by locator

```python
locator = require_locator(track_db, MEDICAL_LOCATOR_TABLE, "record_id", record_id, "Record not found")
attach_debug_headers(request, target=locator["shard_id"])
record = _get_medical_record_row(locator["shard_id"], record_id)
```

### Member-scoped lookup by direct shard computation

```python
shard_id = compute_shard_id(member_id)
rows = query_shard_all(
    shard_id,
    """
    SELECT *
    FROM MedicalRecord
    WHERE MemberID = %s
    ORDER BY DiagnosisDate DESC, RecordID DESC
    """,
    (member_id,),
)
```

### Why this exists

This file is a nice demonstration that the routing model is general, not special-case.

The same logic works for any child table that is member-owned:

- direct member-based route when `member_id` is known
- locator-based route when only child ID is known

This is a sign of a good sharding design: one reusable pattern, many entities.

---

## 8.4 Teams Router

File:

- `backend/app/routers/teams.py`

This is one of the most educational files in the repo because it shows a hybrid object:

- `Team` is global
- `TeamMember` is sharded

That means one logical team can span multiple shards.

### Synchronizing roster rows across shards

```python
def _sync_team_members(track_db, team_id: int, members: list[TeamMemberEntry], captain_id: Optional[int], join_date: str) -> None:
    existing_rows = _existing_team_members(track_db, team_id)
    ...
    for entry in members:
        shard_id = compute_shard_id(entry.member_id)
        ...
        track_db.execute(
            f"""
            INSERT INTO {_team_member_table(shard_id)}
                (TeamID, MemberID, JoinDate, Position, IsCaptain)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (team_id, entry.member_id, join_date, position, is_captain),
        )
```

### Why this exists

A team roster is no longer stored in one table in one DB.

So when the roster changes, the app must:

- inspect all existing shard-local roster rows
- determine what to delete, update, or insert
- send each row to the shard that owns that member

### What problem it solves

Without this logic, a global `Team` row and the shard-local `TeamMember` rows would drift apart.

This is the main complexity introduced by sharding composite objects.

---

### Fan-out team detail reads

```python
def get_team(...):
    attach_debug_headers(request, fanout=shard_ids())
    team = _get_team_or_404(track_db, team_id)
    roster = list_team_roster(team_id)
```

### Why this exists

No single shard owns the full roster of a team.

So a team detail view must:

- read the team header from the metadata DB
- fan out across shards for roster rows
- merge them into one response

### Assignment mapping

This is the best example of the assignment's instruction:

- identify all shards that may contain relevant records, query each, and merge the results

---

## 8.5 Equipment Router

File:

- `backend/app/routers/equipment.py`

This is arguably the richest sharding example in the codebase, because it mixes:

- one global table
- one sharded table
- a cross-shard invariant

### Availability computed from all shards

```python
def _apply_availability(rows: list[dict]) -> list[dict]:
    issued_totals = active_equipment_issue_totals()
    for row in rows:
        issued_quantity = int(issued_totals.get(row["EquipmentID"], 0))
        row["IssuedQuantity"] = issued_quantity
        row["AvailableQuantity"] = int(row["TotalQuantity"]) - issued_quantity
    return rows
```

### Why this exists

Before sharding, availability could be computed from one `EquipmentIssue` table.

After sharding, issue rows are distributed by member.

So "available quantity" becomes a derived cross-shard value.

### What problem it solves

It lets the app preserve a global user-facing concept from fragmented underlying data.

---

### Locked cross-shard stock check

```python
def _locked_active_issue_quantity(track_db, equipment_id: int) -> int:
    issued = 0
    for shard_id in shard_ids():
        track_db.execute(
            f"""
            SELECT COALESCE(SUM(Quantity), 0) AS issued
            FROM {_equipment_issue_table(shard_id)}
            WHERE EquipmentID = %s AND ReturnDate IS NULL
            """,
            (equipment_id,),
        )
        issued += int(track_db.fetchone()["issued"] or 0)
    return issued
```

### Why this exists

When issuing equipment, the app must prevent over-issuing.

That requires checking active issues across every shard, not just the target member's shard.

### What problem it solves

It preserves the global stock invariant:

- active issued quantity across all shards must be less than or equal to total stock

This is a good example of application-level consistency replacing monolithic-table simplicity.

---

### Issue creation

```python
require_member(body.member_id)
shard_id = compute_shard_id(body.member_id)

track_db.execute(
    "SELECT EquipmentID, TotalQuantity FROM Equipment WHERE EquipmentID = %s FOR UPDATE",
    (body.equipment_id,),
)

issued = _locked_active_issue_quantity(track_db, body.equipment_id)
available = int(stock["TotalQuantity"]) - issued

issue_id = allocate_global_id(track_db, "IssueID", requested_id=issue_id)
track_db.execute(
    f"""
    INSERT INTO {_equipment_issue_table(shard_id)}
        (IssueID, EquipmentID, MemberID, IssueDate, ReturnDate, Quantity)
    VALUES (%s, %s, %s, %s, %s, %s)
    """,
    (...),
)
track_db.execute(
    f"""
    INSERT INTO {TRACK_META_DB}.{EQUIPMENT_ISSUE_LOCATOR_TABLE} (issue_id, member_id, shard_id)
    VALUES (%s, %s, %s)
    """,
    (issue_id, body.member_id, shard_id),
)
```

### Why this exists

This operation mixes:

- global row locking in `Equipment`
- cross-shard aggregate checking
- direct shard write
- locator maintenance

It is almost a miniature case study in why sharding makes write paths more complex.

### Assignment mapping

This addresses:

- SubTask 3: insert to correct shard
- SubTask 4: consistency trade-offs

because it shows that consistency is now maintained by app logic across global and shard-local data.

---

### Issue return

```python
locator = require_locator(track_db, EQUIPMENT_ISSUE_LOCATOR_TABLE, "issue_id", issue_id, "Issue record not found")

track_db.execute(
    f"""
    SELECT IssueID, MemberID, IssueDate, ReturnDate
    FROM {_equipment_issue_table(locator['shard_id'])}
    WHERE IssueID = %s
    """,
    (issue_id,),
)
```

### Why this exists

Returning an issued item starts from `issue_id`, not `member_id`.

So the app uses the locator table to recover the owning shard, then updates that exact row.

Again, this is the locator pattern doing real work.

---

## 9. Global ID Allocation

File:

- `backend/app/services/id_generation.py`

The core function is:

```python
def allocate_global_id(db, entity_name: str, requested_id: int | None = None) -> int:
    db.execute(
        f"SELECT next_id FROM {TRACK_META_DB}.id_counters WHERE entity_name = %s FOR UPDATE",
        (entity_name,),
    )
    row = db.fetchone()
    ...
    db.execute(
        f"UPDATE {TRACK_META_DB}.id_counters SET next_id = %s WHERE entity_name = %s",
        (current_next_id + 1, entity_name),
    )
    return current_next_id
```

### Why this exists

In a monolithic DB, IDs were simpler because one table owned one ID space.

After sharding, `LogID`, `RecordID`, `IssueID`, and `MemberID` must remain unique across all shards.

Otherwise:

- locators become ambiguous
- updates by child ID become unsafe
- duplicate-key bugs appear only after the system grows

### Why `FOR UPDATE` matters

This is not just reading the next number. It is locking the row while incrementing it.

That prevents two concurrent requests from being handed the same ID.

### Assignment mapping

This is not explicitly named in the assignment, but it is a crucial implementation detail that makes SubTask 2 and SubTask 3 safe under concurrency.

---

## 10. Debuggability: Making Routing Visible

In `backend/app/main.py`:

```python
@app.middleware("http")
async def shard_debug_headers(request: Request, call_next):
    response = await call_next(request)
    if SHARD_DEBUG:
        shard_target = getattr(request.state, "shard_target", None)
        shard_fanout = getattr(request.state, "shard_fanout", None)
        if shard_target:
            response.headers["X-Shard-Target"] = shard_target
        if shard_fanout:
            response.headers["X-Shard-Fanout"] = shard_fanout
    return response
```

### Why this exists

Sharding bugs are hard to reason about if routing is invisible.

This middleware makes it obvious whether a request:

- hit one shard, or
- fanned out across many shards

### Why this matters for the assignment

The assignment asks for a demo/video showing routing behavior. These headers are built exactly for that kind of explanation.

They also make debugging much easier during development.

---

## 11. Verification And Testing

The assignment does not only ask you to shard the system. It asks you to verify that the sharded system is correct.

The repo's testing and verification updates are a strong answer to that.

## 11.1 Load-Test Helpers Became Shard-Aware

In `backend/loadtest/helpers.py`:

```python
def compute_shard_id(member_id: int) -> int:
    return member_id % len(DB_TRACK_SHARDS)

def fetch_all_shard_rows(table: str, columns: str = "*", where_sql: str = "", params: tuple = ()):
    rows = []
    ...
    for shard_id, _ in iter_shard_dbs():
        ...
        for row in shard_rows:
            row["_shard_id"] = shard_id
        rows.extend(shard_rows)
    return rows
```

### Why this exists

To verify sharding, tests must understand shards too.

A monolithic verifier could not answer:

- which shard a row is actually on
- whether the placement rule is correct
- whether duplicates exist across shards

These helpers make those questions testable.

---

## 11.2 The Consistency Verifier Mirrors The PDF

In `backend/loadtest/verify.py`, there are explicit checks for the assignment's concerns.

Example:

```python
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
            expected = row["MemberID"] % 3
            if row["_shard_id"] != expected:
                ...
```

And locator validation:

```python
def check_locator_integrity() -> bool:
    ...
    for row in meta_cur.fetchall():
        candidates = [
            candidate
            for candidate in fetch_all_shard_rows(...)
            if candidate[shard_id_col] == row[locator_id_col] and candidate["MemberID"] == row["member_id"]
        ]
        if len(candidates) != 1 or candidates[0]["_shard_id"] != row["shard_id"]:
            ...
```

### Why this exists

This turns the assignment's checklist into executable database validation.

It proves:

- rows are placed correctly
- locators are trustworthy
- duplicates are absent
- cross-DB consistency is maintained

### Assignment mapping

This is a direct answer to:

- "What to Verify"
- SubTask 2 verification
- parts of SubTask 4 consistency analysis

---

## 12. Indexes After Sharding

In `backend/sql/05_indexes.sql`:

```sql
CREATE INDEX idx_member_directory_role_shard
    ON member_directory(role, shard_id, member_id);

CREATE INDEX idx_perf_locator_member_shard
    ON performance_log_locator(member_id, shard_id, log_id);

CREATE INDEX idx_perflog_member_date
    ON PerformanceLog(MemberID, RecordDate DESC, LogID DESC);

CREATE INDEX idx_medical_member_date
    ON MedicalRecord(MemberID, DiagnosisDate DESC, RecordID DESC);
```

### Why this exists

Sharding changes the query patterns.

Before sharding, the app often queried one large table.

After sharding, it often does:

- direct lookup inside one shard
- locator lookup in metadata
- fan-out scan across many shard-local tables

The indexes are aligned with those new access patterns.

### What problem it solves

Without new indexes:

- locator lookups get slower
- member/date queries inside shards get slower
- fan-out merges become more expensive

So indexing had to evolve alongside routing.

### Assignment mapping

This supports:

- SubTask 3: practical routing performance
- SubTask 4: scalability analysis

---

## 13. Benchmarks And Trade-Off Analysis

The assignment asks for more than just correctness. It asks for scalability and trade-offs analysis.

The repo handles that in:

- `backend/benchmark/benchmark.py`

## 13.1 Benchmark Workloads Now Match The Sharded Reality

Example:

```python
"GET /api/members [admin]": [
    {"db": db_name, "label": f"{db_name}.Member fanout", "sql": "SELECT * FROM Member ORDER BY MemberID"}
    for db_name in TRACK_SHARD_DBS
],
```

Versus a direct member lookup:

```python
f"GET /api/members/{player_id} [admin]": [
    {"db": player_shard, "label": "member lookup", "sql": "SELECT * FROM Member WHERE MemberID = %s", "params": (player_id,)},
    ...
]
```

And a fan-out team roster:

```python
*[{
    "db": db_name,
    "label": f"{db_name}.roster shard",
    "sql": "SELECT tm.*, m.Name, m.Role, m.Email FROM TeamMember tm JOIN Member m ON tm.MemberID = m.MemberID WHERE tm.TeamID = %s",
    "params": (team_id,),
} for db_name in TRACK_SHARD_DBS]
```

### Why this exists

Sharding changes performance in a non-uniform way.

Some workloads improve:

- direct member-keyed lookups

Some workloads become more expensive:

- admin/global fan-out views
- cross-shard aggregation

The benchmark code was updated to reflect those real routing patterns instead of pretending the system is still monolithic.

### Assignment mapping

This directly supports:

- SubTask 4: scalability analysis

---

## 13.2 The Real Trade-Off Story

This codebase makes the trade-offs concrete.

### Horizontal vs vertical scaling

Horizontal scaling here means:

- member-owned runtime data is split across shard DBs

Vertical scaling would have meant:

- keep one DB and just make that one database stronger

### Consistency

Consistency is still strong in many places, but now it depends on app logic:

- locator rows must match shard rows
- `member_directory` must match `Member`
- equipment invariants must aggregate all shards
- cross-DB member creation must stay atomic enough

### Availability

If one shard is down:

- direct requests for members on that shard fail
- some fan-out requests become incomplete or fail

This is why `ping_track_topology()` and shard-aware health are useful.

### Partition tolerance

This repo simulates shards on one MySQL server, so it is not a fully independent distributed cluster.

That is a limitation, but also a deliberate assignment-friendly simplification.

### Why this matters

This is the material you should use in the written analysis section of the report.

The code is already showing the answers:

- direct shard reads are efficient
- fan-out reads are more complex
- consistency is no longer "free"
- some coordination remains centralized in metadata/global tables

---

## 14. What The Older Code Still Does

The older code is still important, just not the main focus of Assignment 4.

Examples:

- auth and refresh-token handling still live in `backend/app/auth/`
- validation still lives in `backend/app/services/validation.py`
- role checks still live in `backend/app/services/rbac.py`
- audit logging still lives in `backend/app/services/audit.py`
- many global routes like tournaments and events still mostly use `olympia_track`

### Why mention this at all

Because it helps you separate:

- the business feature layer
- the sharding adaptation layer

That distinction is useful when explaining the code in a report or viva.

---

## 15. Suggested Reading Order

If you want to study the repo efficiently, use this order:

1. `backend/docs/ARCHITECTURE.md`
2. `backend/sql/02_project_tables.sql`
3. `backend/sql/migrate_to_member_shards.py`
4. `backend/app/config.py`
5. `backend/app/database.py`
6. `backend/app/services/sharding.py`
7. `backend/app/routers/members.py`
8. `backend/app/routers/performance.py`
9. `backend/app/routers/medical.py`
10. `backend/app/routers/teams.py`
11. `backend/app/routers/equipment.py`
12. `backend/loadtest/verify.py`
13. `backend/benchmark/benchmark.py`

Why this order works:

- first understand the storage model
- then understand migration
- then understand runtime routing
- then understand correctness verification
- then understand performance and trade-offs

---

## 16. Final Mental Model

If you remember nothing else, remember this:

- `olympia_track` is the global coordination and metadata DB
- `olympia_track_shard_0/1/2` store member-owned runtime rows
- the routing rule is `MemberID % 3`
- if the app knows `member_id`, it can jump directly to one shard
- if the app only knows `log_id` or `record_id` or `issue_id`, it first uses a locator table
- if the request is global, it fans out across shards and merges results
- migration code moves old rows into shards and proves the move was correct
- benchmark and verification code exist because sharding is not just about placement, but also about proving correctness and understanding trade-offs

That is the real story of how this codebase fits Assignment 4.
