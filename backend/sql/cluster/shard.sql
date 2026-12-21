-- Shard node schema. Applied to the shard database on every shard node.
-- Each shard holds the member-owned tables for the buckets it owns.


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
    PRIMARY KEY (TeamID, MemberID),
    FOREIGN KEY (MemberID) REFERENCES Member(MemberID)
        ON DELETE CASCADE ON UPDATE CASCADE
);

CREATE TABLE IF NOT EXISTS PerformanceLog (
    LogID       INT PRIMARY KEY,
    MemberID    INT NOT NULL,
    SportID     INT NOT NULL,
    MetricName  VARCHAR(50) NOT NULL,
    MetricValue DECIMAL(10,2) NOT NULL,
    RecordDate  DATE NOT NULL,
    FOREIGN KEY (MemberID) REFERENCES Member(MemberID)
        ON DELETE CASCADE ON UPDATE CASCADE
);

CREATE TABLE IF NOT EXISTS MedicalRecord (
    RecordID         INT PRIMARY KEY,
    MemberID         INT NOT NULL,
    MedicalCondition VARCHAR(100) NOT NULL,
    DiagnosisDate    DATE NOT NULL,
    RecoveryDate     DATE,
    Status           ENUM('Active','Recovered','Chronic') NOT NULL,
    CHECK (RecoveryDate IS NULL OR RecoveryDate >= DiagnosisDate),
    FOREIGN KEY (MemberID) REFERENCES Member(MemberID)
        ON DELETE CASCADE ON UPDATE CASCADE
);

CREATE TABLE IF NOT EXISTS EquipmentIssue (
    IssueID     INT PRIMARY KEY,
    EquipmentID INT NOT NULL,
    MemberID    INT NOT NULL,
    IssueDate   DATE NOT NULL,
    ReturnDate  DATE,
    Quantity    INT NOT NULL CHECK (Quantity > 0),
    CHECK (ReturnDate IS NULL OR ReturnDate >= IssueDate),
    FOREIGN KEY (MemberID) REFERENCES Member(MemberID)
        ON DELETE CASCADE ON UPDATE CASCADE
);


-- Tamper-detection triggers on this node log here (the auth DB lives on a
-- different server). The API aggregates these logs across shards.
CREATE TABLE IF NOT EXISTS direct_modification_log (
    id           BIGINT AUTO_INCREMENT PRIMARY KEY,
    detected_at  TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    db_user      VARCHAR(100) NOT NULL,
    table_name   VARCHAR(100) NOT NULL,
    operation    ENUM('INSERT','UPDATE','DELETE') NOT NULL,
    row_key      VARCHAR(255),
    details      TEXT
);

CREATE INDEX idx_member_role
    ON Member(Role, MemberID);

CREATE INDEX idx_teammember_memberid_teamid
    ON TeamMember(MemberID, TeamID);

CREATE INDEX idx_teammember_teamid_memberid
    ON TeamMember(TeamID, MemberID);

CREATE INDEX idx_perflog_member_date
    ON PerformanceLog(MemberID, RecordDate DESC, LogID DESC);

CREATE INDEX idx_medical_member_date
    ON MedicalRecord(MemberID, DiagnosisDate DESC, RecordID DESC);

CREATE INDEX idx_eqissue_return_eq_qty
    ON EquipmentIssue(ReturnDate, EquipmentID, Quantity);

CREATE INDEX idx_eqissue_member_date
    ON EquipmentIssue(MemberID, IssueDate DESC, IssueID DESC);

