# IITGN Shard Setup Runbook for Team Stava

This guide is for the provided IITGN distributed MySQL setup.

Team database/user:

```text
Team name: Stava
Username: Stava
Database: Stava
Password: password@123
Host: 10.0.116.184
```

## 1. Confirm Network Access

You must be on the IITGN network or VPN.

```powershell
ping 10.0.116.184
```

If ping is blocked, still try MySQL directly:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava
```

Enter password:

```text
password@123
```

## 2. Open phpMyAdmin

Use these URLs only for visual checking/debugging:

```text
Shard 0 UI: http://10.0.116.184:8081
Shard 1 UI: http://10.0.116.184:8082
Shard 2 UI: http://10.0.116.184:8083
```

Login:

```text
Username: Stava
Password: password@123
Server: keep empty
```

Important: the `8081`, `8082`, and `8083` ports are phpMyAdmin web ports. The MySQL ports are `3307`, `3308`, and `3309`.

### What to Do in phpMyAdmin

Open each shard UI in a browser:

```text
http://10.0.116.184:8081
http://10.0.116.184:8082
http://10.0.116.184:8083
```

On the login page:

```text
Username: Stava
Password: password@123
Server: leave blank
```

After login:

```text
1. Click database Stava from the left sidebar.
2. Click table Member.
3. Click Browse.
4. Verify that each shard has only its assigned MemberID values.
```

Expected visual result:

```text
phpMyAdmin 8081 / MySQL 3307 / shard 0:
  MemberID 3, 6, 9

phpMyAdmin 8082 / MySQL 3308 / shard 1:
  MemberID 1, 4, 7

phpMyAdmin 8083 / MySQL 3309 / shard 2:
  MemberID 2, 5, 8
```

To run SQL inside phpMyAdmin:

```text
1. Select database Stava.
2. Click the SQL tab.
3. Paste a query.
4. Click Go.
```

Useful phpMyAdmin SQL checks:

```sql
SHOW TABLES;
```

```sql
SELECT MemberID, Name, MOD(MemberID, 3) AS expected_shard
FROM Member
ORDER BY MemberID;
```

```sql
SELECT COUNT(*) AS member_count
FROM Member;
```

For shard 0 only, also check routing metadata:

```sql
SELECT *
FROM member_directory
ORDER BY member_id;
```

```sql
SELECT *
FROM id_counters;
```

### phpMyAdmin Video Script

Say this while showing the browser:

```text
These are the phpMyAdmin UIs provided for visualizing the three MySQL shards.
They are not used by the application for query routing; the application connects through MySQL ports 3307, 3308, and 3309.

On shard 0, Member contains IDs 3, 6, and 9 because each has MemberID % 3 = 0.
On shard 1, Member contains IDs 1, 4, and 7 because each has MemberID % 3 = 1.
On shard 2, Member contains IDs 2, 5, and 8 because each has MemberID % 3 = 2.

This confirms that the data is horizontally partitioned with no intentional duplication.
```

## 3. Connect to Each Shard from CLI

Open three terminals or run one by one.

Shard 0:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava
```

Shard 1:

```powershell
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava
```

Shard 2:

```powershell
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava
```

Inside each MySQL shell, verify where you are:

```sql
SELECT @@hostname;
SELECT DATABASE();
SHOW TABLES;
```

## 4. Sharding Design to Use

Use this in the report and video:

```text
Shard key: MemberID
Partitioning strategy: Hash-based sharding
Routing rule: shard_id = MemberID % 3

MemberID % 3 = 0 -> Shard 0 -> port 3307
MemberID % 3 = 1 -> Shard 1 -> port 3308
MemberID % 3 = 2 -> Shard 2 -> port 3309
```

Tables to shard:

```text
Member
TeamMember
PerformanceLog
MedicalRecord
EquipmentIssue
```

Keep non-sharded/global tables on Shard 0 / port `3307`:

```text
users
sessions
audit_log
Sport
Venue
Tournament
Team
Event
Participation
Equipment
PracticeSession
member_directory
performance_log_locator
medical_record_locator
equipment_issue_locator
id_counters
```

## 5. Update backend/.env for Stava

From the repo root:

```powershell
Copy-Item backend\.env.example backend\.env
notepad backend\.env
```

For the current single-port local code path, set:

```env
DB_HOST=10.0.116.184
DB_PORT=3307
DB_USER=Stava
DB_PASSWORD=password@123
AUTH_DB_NAME=Stava
TEAM_DB=Stava
SHARD_PORTS=3307,3308,3309
DB_POOL_SIZE=8
AUTH_DB_POOL_SIZE=8
META_DB_POOL_SIZE=8
SHARD_DB_POOL_SIZE=6
TRACK_META_DB=Stava
TRACK_LEGACY_DB=Stava
TRACK_SHARD_DBS=Stava,Stava,Stava
SHARD_COUNT=3
SHARD_DEBUG=true
API_CONTEXT_SECRET=7289d4d3b76b1fc8690a009ee214f37e5c7fc6e08cce989876a6e1249108dfd4
JWT_SECRET=change-this-to-a-random-32-char-string
JWT_EXPIRY_HOURS=8
```

Note: this only points the current app at port `3307`. To fully use all three IITGN MySQL ports from the app, the connection layer must support per-shard ports:

```text
shard 0 -> 10.0.116.184:3307/Stava
shard 1 -> 10.0.116.184:3308/Stava
shard 2 -> 10.0.116.184:3309/Stava
```

## 6. Create Tables on the Provided Shards

Because you are restricted to only the `Stava` database, do not run scripts that try to create/drop databases like `olympia_track` or `olympia_track_shard_0`.

Use phpMyAdmin or CLI to create only tables inside `Stava`.

Start by checking each shard:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava -e "SHOW TABLES;"
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava -e "SHOW TABLES;"
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava -e "SHOW TABLES;"
```

If tables already exist, do not drop anything unless you are sure it is your own test data.

## 7. Minimal Sharded Table DDL

Run this on all three shards.

Shard 0:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava
```

Shard 1:

```powershell
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava
```

Shard 2:

```powershell
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava
```

Inside each shell:

```sql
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
);

CREATE TABLE IF NOT EXISTS TeamMember (
    TeamID    INT NOT NULL,
    MemberID  INT NOT NULL,
    JoinDate  DATE NOT NULL,
    Position  VARCHAR(30),
    IsCaptain BOOLEAN DEFAULT FALSE,
    PRIMARY KEY (TeamID, MemberID)
);

CREATE TABLE IF NOT EXISTS PerformanceLog (
    LogID       INT PRIMARY KEY,
    MemberID    INT NOT NULL,
    SportID     INT NOT NULL,
    MetricName  VARCHAR(50) NOT NULL,
    MetricValue DECIMAL(10,2) NOT NULL,
    RecordDate  DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS MedicalRecord (
    RecordID         INT PRIMARY KEY,
    MemberID         INT NOT NULL,
    MedicalCondition VARCHAR(100) NOT NULL,
    DiagnosisDate    DATE NOT NULL,
    RecoveryDate     DATE,
    Status           ENUM('Active','Recovered','Chronic') NOT NULL,
    CHECK (RecoveryDate IS NULL OR RecoveryDate >= DiagnosisDate)
);

CREATE TABLE IF NOT EXISTS EquipmentIssue (
    IssueID     INT PRIMARY KEY,
    EquipmentID INT NOT NULL,
    MemberID    INT NOT NULL,
    IssueDate   DATE NOT NULL,
    ReturnDate  DATE,
    Quantity    INT NOT NULL CHECK (Quantity > 0),
    CHECK (ReturnDate IS NULL OR ReturnDate >= IssueDate)
);
```

## 8. Create Global Tables on Shard 0 Only

Connect to shard 0:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava
```

Inside MySQL:

```sql
CREATE TABLE IF NOT EXISTS member_directory (
    member_id INT PRIMARY KEY,
    shard_id  INT NOT NULL,
    name      VARCHAR(100) NOT NULL,
    role      ENUM('Player','Coach','Admin') NOT NULL,
    email     VARCHAR(100) NOT NULL UNIQUE,
    CHECK (shard_id BETWEEN 0 AND 2)
);

CREATE TABLE IF NOT EXISTS performance_log_locator (
    log_id    INT PRIMARY KEY,
    member_id INT NOT NULL,
    shard_id  INT NOT NULL,
    CHECK (shard_id BETWEEN 0 AND 2)
);

CREATE TABLE IF NOT EXISTS medical_record_locator (
    record_id INT PRIMARY KEY,
    member_id INT NOT NULL,
    shard_id  INT NOT NULL,
    CHECK (shard_id BETWEEN 0 AND 2)
);

CREATE TABLE IF NOT EXISTS equipment_issue_locator (
    issue_id  INT PRIMARY KEY,
    member_id INT NOT NULL,
    shard_id  INT NOT NULL,
    CHECK (shard_id BETWEEN 0 AND 2)
);

CREATE TABLE IF NOT EXISTS id_counters (
    entity_name VARCHAR(50) PRIMARY KEY,
    next_id     INT NOT NULL CHECK (next_id >= 1)
);
```

To create the original app's auth and non-sharded global tables on shard 0, run this from the repo root:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava < backend/sql/stava_shard0_global_tables.sql
```

This creates:

```text
users
sessions
audit_log
Sport
Venue
Tournament
Team
Event
Participation
Equipment
PracticeSession
```

It also seeds a demo admin:

```text
Username: vikram_admin
Password: admin123
```

## 9. Insert Demo Data into Correct Shards

Shard 0 means `MemberID % 3 = 0`. Connect to port `3307`:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava
```

```sql
INSERT INTO Member
(MemberID, Name, Age, Email, ContactNumber, Gender, Role, JoinDate)
VALUES
(3, 'Rohan Das', 21, 'rohan.stava@iitgn.ac.in', '9876543203', 'M', 'Player', '2024-08-15'),
(6, 'Kavya Iyer', 20, 'kavya.stava@iitgn.ac.in', '9876543206', 'F', 'Player', '2024-08-20'),
(9, 'Siddharth Nair', 23, 'siddharth.stava@iitgn.ac.in', '9876543209', 'M', 'Player', '2024-08-05');
```

Shard 1 means `MemberID % 3 = 1`. Connect to port `3308`:

```powershell
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava
```

```sql
INSERT INTO Member
(MemberID, Name, Age, Email, ContactNumber, Gender, Role, JoinDate)
VALUES
(1, 'Aarav Sharma', 19, 'aarav.stava@iitgn.ac.in', '9876543201', 'M', 'Player', '2024-08-01'),
(4, 'Priya Singh', 19, 'priya.stava@iitgn.ac.in', '9876543204', 'F', 'Player', '2024-09-01'),
(7, 'Vikash Yadav', 21, 'vikash.stava@iitgn.ac.in', '9876543207', 'M', 'Player', '2024-09-05');
```

Shard 2 means `MemberID % 3 = 2`. Connect to port `3309`:

```powershell
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava
```

```sql
INSERT INTO Member
(MemberID, Name, Age, Email, ContactNumber, Gender, Role, JoinDate)
VALUES
(2, 'Meera Patel', 20, 'meera.stava@iitgn.ac.in', '9876543202', 'F', 'Player', '2024-08-01'),
(5, 'Arjun Mehta', 22, 'arjun.stava@iitgn.ac.in', '9876543205', 'M', 'Player', '2024-08-10'),
(8, 'Ananya Joshi', 19, 'ananya.stava@iitgn.ac.in', '9876543208', 'F', 'Player', '2024-09-10');
```

## 10. Populate Directory Table on Shard 0

Connect to shard 0:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava
```

Inside MySQL:

```sql
INSERT INTO member_directory (member_id, shard_id, name, role, email)
VALUES
(3, 0, 'Rohan Das', 'Player', 'rohan.stava@iitgn.ac.in'),
(6, 0, 'Kavya Iyer', 'Player', 'kavya.stava@iitgn.ac.in'),
(9, 0, 'Siddharth Nair', 'Player', 'siddharth.stava@iitgn.ac.in'),
(1, 1, 'Aarav Sharma', 'Player', 'aarav.stava@iitgn.ac.in'),
(4, 1, 'Priya Singh', 'Player', 'priya.stava@iitgn.ac.in'),
(7, 1, 'Vikash Yadav', 'Player', 'vikash.stava@iitgn.ac.in'),
(2, 2, 'Meera Patel', 'Player', 'meera.stava@iitgn.ac.in'),
(5, 2, 'Arjun Mehta', 'Player', 'arjun.stava@iitgn.ac.in'),
(8, 2, 'Ananya Joshi', 'Player', 'ananya.stava@iitgn.ac.in');

INSERT INTO id_counters (entity_name, next_id)
VALUES
('MemberID', 10),
('LogID', 1),
('RecordID', 1),
('IssueID', 1)
ON DUPLICATE KEY UPDATE next_id = VALUES(next_id);
```

## 11. Verify Correct Partitioning

Run these from PowerShell:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava -e "SELECT MemberID, Name, MOD(MemberID, 3) AS expected_shard FROM Member ORDER BY MemberID;"
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava -e "SELECT MemberID, Name, MOD(MemberID, 3) AS expected_shard FROM Member ORDER BY MemberID;"
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava -e "SELECT MemberID, Name, MOD(MemberID, 3) AS expected_shard FROM Member ORDER BY MemberID;"
```

Expected:

```text
Port 3307 should show expected_shard = 0 only.
Port 3308 should show expected_shard = 1 only.
Port 3309 should show expected_shard = 2 only.
```

Count rows:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava -e "SELECT COUNT(*) AS shard0_members FROM Member;"
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava -e "SELECT COUNT(*) AS shard1_members FROM Member;"
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava -e "SELECT COUNT(*) AS shard2_members FROM Member;"
```

Check no duplicate `MemberID` manually:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava -e "SELECT MemberID FROM Member;"
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava -e "SELECT MemberID FROM Member;"
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava -e "SELECT MemberID FROM Member;"
```

## 12. Demo Query Routing

Single lookup examples:

```text
MemberID 6 -> 6 % 3 = 0 -> query port 3307
MemberID 7 -> 7 % 3 = 1 -> query port 3308
MemberID 8 -> 8 % 3 = 2 -> query port 3309
```

Run:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava -e "SELECT * FROM Member WHERE MemberID = 6;"
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava -e "SELECT * FROM Member WHERE MemberID = 7;"
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava -e "SELECT * FROM Member WHERE MemberID = 8;"
```

Negative check:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava -e "SELECT * FROM Member WHERE MemberID = 7;"
```

Expected: no row, because `7 % 3 = 1`, so member 7 belongs on port `3308`.

Best one-command application-router demo:

```powershell
cd backend
python shard_demo.py lookup 7
```

Expected explanation:

```text
7 % 3 = 1, so the router connects only to shard 1 on port 3308.
```

## 13. Demo Range Query Across All Shards

Range query means the app must fan out to all shards and merge results.

Best demo command from the repo root:

```powershell
cd backend
python shard_demo.py range 2 8
```

This one command connects to all three shards:

```text
Shard 0 -> 10.0.116.184:3307
Shard 1 -> 10.0.116.184:3308
Shard 2 -> 10.0.116.184:3309
```

Expected merged result:

```text
MemberID 2, 3, 4, 5, 6, 7, 8
```

Use this for the video because it demonstrates application-level fan-out and merge behavior.

To verify correct sharding and no duplicate `MemberID` values:

```powershell
cd backend
python shard_demo.py verify
```

Run manually:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava -e "SELECT MemberID, Name FROM Member WHERE MemberID BETWEEN 1 AND 9;"
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava -e "SELECT MemberID, Name FROM Member WHERE MemberID BETWEEN 1 AND 9;"
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava -e "SELECT MemberID, Name FROM Member WHERE MemberID BETWEEN 1 AND 9;"
```

In the explanation:

```text
A range query cannot be routed to one shard using MemberID % 3, because IDs in the range may exist on all shards.
Therefore, the application sends the range query to all three shards, collects rows, sorts by MemberID, and returns the merged result.
```

## 14. Insert Routing Demo

Suppose inserting:

```text
MemberID = 10
10 % 3 = 1
Target shard = shard 1
Target port = 3308
```

Run:

```powershell
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava
```

Inside MySQL:

```sql
INSERT INTO Member
(MemberID, Name, Age, Email, ContactNumber, Gender, Role, JoinDate)
VALUES
(10, 'Demo Insert', 21, 'demo.insert.stava@iitgn.ac.in', '9999999999', 'O', 'Player', '2026-04-17');
```

Update directory on shard 0:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava
```

```sql
INSERT INTO member_directory (member_id, shard_id, name, role, email)
VALUES (10, 1, 'Demo Insert', 'Player', 'demo.insert.stava@iitgn.ac.in');
```

Verify:

```powershell
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava -e "SELECT * FROM Member WHERE MemberID = 10;"
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava -e "SELECT * FROM Member WHERE MemberID = 10;"
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava -e "SELECT * FROM Member WHERE MemberID = 10;"
```

Expected: row exists only on port `3308`.

### Better Real-Time Application Insert Demo

Use this for the video if you want to show the application routing an insert in real time.

Start the actual FastAPI app:

```powershell
cd backend
uvicorn app.main:app --reload --port 8000
```

Open the real app shard demo UI:

```text
http://127.0.0.1:8000/ui/shard-demo
```

Do not use `/ui/login` for the shard-only demo unless you have also created the auth tables (`users`, `sessions`, `audit_log`) on shard 0. The shard demo page does not require login.

This page is inside the actual `backend/app` package:

```text
backend/app/routers/shard_demo_ui.py
backend/app/services/iitgn_shard_router.py
```

What to show:

```text
1. Enter MemberID 11 in the form.
2. Click Insert Member.
3. The page shows 11 % 3 = 2.
4. It reports target shard 2 and target MySQL port 3309.
5. Open phpMyAdmin 8083 and verify MemberID 11 appears in Stava -> Member.
6. Open phpMyAdmin 8081 and 8082 and verify MemberID 11 is not there.
```

You can also use the page for:

```text
Point lookup:
  /ui/shard-demo/lookup?member_id=7

Range query:
  /ui/shard-demo/range?start_id=2&end_id=11

Verification:
  /ui/shard-demo/verify
```

Alternative API-only demo:

```powershell
cd backend
uvicorn shard_api_demo:app --reload --port 8010
```

Open the API docs:

```text
http://127.0.0.1:8010/docs
```

Health check:

```powershell
curl http://127.0.0.1:8010/health
```

Insert a member through the application router:

```powershell
curl -X POST http://127.0.0.1:8010/members `
  -H "Content-Type: application/json" `
  -d "{\"member_id\": 11, \"name\": \"Realtime Route\", \"age\": 22, \"email\": \"realtime.route.stava@iitgn.ac.in\", \"contact_number\": \"9999999911\", \"gender\": \"O\", \"role\": \"Player\", \"join_date\": \"2026-04-17\"}"
```

Expected routing:

```text
11 % 3 = 2
Target shard = shard 2
Target MySQL port = 3309
```

The API response should include:

```json
{
  "success": true,
  "message": "Member inserted through application router",
  "routing": {
    "shard_key": "MemberID",
    "rule": "11 % 3",
    "target_shard": 2,
    "target_port": 3309
  }
}
```

Verify by lookup through the application:

```powershell
curl http://127.0.0.1:8010/members/11
```

Verify directly on the target shard:

```powershell
mysql -h 10.0.116.184 -P 3309 -u Stava -p Stava -e "SELECT MemberID, Name, MOD(MemberID, 3) AS shard FROM Member WHERE MemberID = 11;"
```

Verify it is not on the wrong shards:

```powershell
mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava -e "SELECT MemberID, Name FROM Member WHERE MemberID = 11;"
mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava -e "SELECT MemberID, Name FROM Member WHERE MemberID = 11;"
```

Then open phpMyAdmin:

```text
http://10.0.116.184:8083
```

Go to:

```text
Stava -> Member -> Browse
```

You should see `MemberID = 11` on shard 2 only.

Application range query demo:

```powershell
curl "http://127.0.0.1:8010/members?start_id=2&end_id=11"
```

This one API call fans out to all three shards and returns one merged result.

## 15. What to Say in the Video

Use this script:

```text
We are Team Stava. We used the provided IITGN MySQL shards at host 10.0.116.184.

Our shard key is MemberID because it has high cardinality, it is stable after insertion, and most member-owned tables reference it.

We use hash partitioning:
shard_id = MemberID % 3.

Shard 0 is on MySQL port 3307, shard 1 is on port 3308, and shard 2 is on port 3309.

Member-owned tables such as Member, TeamMember, PerformanceLog, MedicalRecord, and EquipmentIssue are partitioned across shards.

Global metadata and locator tables are stored on shard 0. Locator tables map record IDs to the correct shard for direct lookup.

Single-key lookups and inserts go to exactly one shard. Range queries fan out to all three shards and merge results.
```

## 16. Report Notes

Add these points to the report:

```text
Shard key: MemberID.

Reason:
- High cardinality: every member has a unique MemberID.
- Query-aligned: most APIs operate on member profiles, performance logs, medical records, team membership, or equipment issues by MemberID.
- Stable: MemberID does not change after insertion.

Partitioning strategy:
- Hash-based partitioning using MemberID % 3.
- It distributes consecutive MemberIDs evenly across three shards.

Expected distribution:
- With sequential IDs, distribution is approximately one-third per shard.
- Risk of skew is low unless IDs are manually assigned in a biased pattern.

Shard isolation:
- Three IITGN MySQL instances are used through ports 3307, 3308, and 3309.
- Each instance contains the Stava database.
- Shard 0 also stores global metadata and locator tables.

Availability limitation:
- If one shard goes down, records belonging to that shard are unavailable.
- Other shards can still serve their own records.

Consistency limitation:
- Cross-shard operations are harder than single-database transactions.
- Directory/locator tables must be kept consistent with shard writes.

Range query limitation:
- Range queries may need fan-out to all shards because hash partitioning does not preserve numeric order.
```
