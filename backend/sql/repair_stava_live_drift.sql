-- Repair script for the current live Stava shard drift observed on 2026-04-17.
-- Target topology:
--   shard 0 -> 10.0.116.184:3307 / Stava
--   shard 1 -> 10.0.116.184:3308 / Stava
--   shard 2 -> 10.0.116.184:3309 / Stava
--
-- This file is intentionally a runbook-style SQL script:
-- - run each block against the specified shard/port
-- - verify after each block
-- - do not run blindly on a different environment

-- =========================================================
-- 1. Fix member_directory entry for MemberID = 18
-- Run on shard 0 / metadata DB:
--   mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava
-- =========================================================

SELECT *
FROM member_directory
WHERE member_id = 18;

UPDATE member_directory
SET shard_id = 0
WHERE member_id = 18
  AND shard_id = 1;

SELECT *
FROM member_directory
WHERE member_id = 18;


-- =========================================================
-- 2. Remove orphan MemberID = 130
-- Source row lived on shard 1 / port 3308, but it reused the same unique
-- email as MemberID = 18:
--   realtime.route.stava@iitgn.ac.in
--
-- Because member_directory enforces UNIQUE(email), this row could never be
-- represented consistently in metadata. Combined with the fact that the row
-- had no auth row and no child-table references, the correct repair is to
-- delete the orphan shard row rather than invent a new email in shared data.
--
-- First inspect the source member row on shard 1:
--   mysql -h 10.0.116.184 -P 3308 -u Stava -p Stava
-- =========================================================

SELECT MemberID, Name, Role, Email
FROM Member
WHERE MemberID = 130;

-- Confirm there is no auth row / child data:
SELECT COUNT(*) AS user_rows
FROM users
WHERE member_id = 130;

SELECT COUNT(*) AS team_member_rows
FROM TeamMember
WHERE MemberID = 130;

SELECT COUNT(*) AS performance_rows
FROM PerformanceLog
WHERE MemberID = 130;

SELECT COUNT(*) AS medical_rows
FROM MedicalRecord
WHERE MemberID = 130;

SELECT COUNT(*) AS equipment_issue_rows
FROM EquipmentIssue
WHERE MemberID = 130;

-- Then delete the orphan row on shard 1 / 3308:
DELETE FROM Member
WHERE MemberID = 130;

SELECT COUNT(*) AS remaining_member_rows
FROM Member
WHERE MemberID = 130;


-- =========================================================
-- 3. Move EquipmentIssue IssueID = 21 / MemberID = 1
-- Current bad state:
--   row is on shard 0 / 3307
--   should be on shard 1 / 3308 because 1 % 3 = 1
-- Locator row already says shard_id = 1, so the data row should be moved.
-- =========================================================

-- 3a. Inspect the source row on shard 0 / 3307
SELECT *
FROM EquipmentIssue
WHERE IssueID = 21
  AND MemberID = 1;

-- 3b. Insert the row on shard 1 / 3308
INSERT INTO EquipmentIssue (IssueID, EquipmentID, MemberID, IssueDate, ReturnDate, Quantity)
VALUES (21, 1, 1, '2026-04-18', NULL, 1);

SELECT *
FROM EquipmentIssue
WHERE IssueID = 21
  AND MemberID = 1;

-- 3c. Delete the misplaced row from shard 0 / 3307
DELETE FROM EquipmentIssue
WHERE IssueID = 21
  AND MemberID = 1;

SELECT *
FROM EquipmentIssue
WHERE IssueID = 21
  AND MemberID = 1;


-- =========================================================
-- 4. Post-repair verification
-- =========================================================

-- Run on shard 0 / 3307
SELECT *
FROM member_directory
WHERE member_id = 18;

SELECT *
FROM equipment_issue_locator
WHERE issue_id = 21;

-- Run on shard 1 / 3308
SELECT *
FROM EquipmentIssue
WHERE IssueID = 21
  AND MemberID = 1;

SELECT COUNT(*) AS member_130_rows
FROM Member
WHERE MemberID = 130;

-- Run on shard 0 / 3307
SELECT *
FROM EquipmentIssue
WHERE IssueID = 21
  AND MemberID = 1;
