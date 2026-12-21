-- Primary node: auth DB + metadata DB.
-- Applied by scripts/bootstrap_cluster.py (idempotent: CREATE ... IF NOT EXISTS).

CREATE DATABASE IF NOT EXISTS olympia_auth;
CREATE DATABASE IF NOT EXISTS olympia_track;

USE olympia_auth;

CREATE TABLE IF NOT EXISTS users (
    user_id       INT AUTO_INCREMENT PRIMARY KEY,
    username      VARCHAR(50)  NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    role          ENUM('Admin', 'Player', 'Coach') NOT NULL DEFAULT 'Player',
    member_id     INT UNIQUE,
    is_active     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id  INT AUTO_INCREMENT PRIMARY KEY,
    user_id     INT NOT NULL,
    token_hash  VARCHAR(255) NOT NULL UNIQUE,
    issued_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at  TIMESTAMP NOT NULL,
    is_revoked  BOOLEAN NOT NULL DEFAULT FALSE,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    INDEX idx_sessions_expiry (expires_at)
);

CREATE TABLE IF NOT EXISTS audit_log (
    log_id      BIGINT AUTO_INCREMENT PRIMARY KEY,
    timestamp   TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    user_id     INT,
    username    VARCHAR(50),
    action      VARCHAR(20)  NOT NULL,
    table_name  VARCHAR(50),
    record_id   VARCHAR(100),
    status      ENUM('SUCCESS','FAILURE','UNAUTHORIZED') NOT NULL,
    details     TEXT,
    ip_address  VARCHAR(45),
    prev_hash   VARCHAR(64)  NOT NULL,
    entry_hash  VARCHAR(64)  NOT NULL
);

-- Single-row head of the hash chain; writers lock it FOR UPDATE so the chain
-- stays linear across threads / processes.
CREATE TABLE IF NOT EXISTS audit_chain_head (
    id        TINYINT PRIMARY KEY,
    last_hash VARCHAR(64) NOT NULL
);
INSERT IGNORE INTO audit_chain_head (id, last_hash) VALUES (1, REPEAT('0', 64));

CREATE TABLE IF NOT EXISTS direct_modification_log (
    id           BIGINT AUTO_INCREMENT PRIMARY KEY,
    detected_at  TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    db_user      VARCHAR(100) NOT NULL,
    table_name   VARCHAR(100) NOT NULL,
    operation    ENUM('INSERT','UPDATE','DELETE') NOT NULL,
    row_key      VARCHAR(255),
    details      TEXT
);

USE olympia_track;

CREATE TABLE IF NOT EXISTS Sport (
    SportID           INT PRIMARY KEY,
    SportName         VARCHAR(50) NOT NULL UNIQUE,
    Category          ENUM('Individual','Team','Dual') NOT NULL,
    MaxPlayersPerTeam INT CHECK (MaxPlayersPerTeam > 0)
);

CREATE TABLE IF NOT EXISTS Venue (
    VenueID     INT PRIMARY KEY,
    VenueName   VARCHAR(100) NOT NULL,
    Location    VARCHAR(200) NOT NULL,
    Capacity    INT CHECK (Capacity > 0),
    SurfaceType VARCHAR(30)
);

CREATE TABLE IF NOT EXISTS Tournament (
    TournamentID   INT PRIMARY KEY,
    TournamentName VARCHAR(100) NOT NULL UNIQUE,
    StartDate      DATE NOT NULL,
    EndDate        DATE NOT NULL,
    Description    VARCHAR(255),
    Status         ENUM('Upcoming', 'Ongoing', 'Completed') NOT NULL,
    CHECK (EndDate >= StartDate)
);

CREATE TABLE IF NOT EXISTS Team (
    TeamID     INT PRIMARY KEY,
    TeamName   VARCHAR(50) NOT NULL,
    CoachID    INT,
    CaptainID  INT,
    SportID    INT NOT NULL,
    FormedDate DATE NOT NULL,
    FOREIGN KEY (SportID) REFERENCES Sport(SportID)
        ON DELETE RESTRICT ON UPDATE CASCADE
);

CREATE TABLE IF NOT EXISTS Event (
    EventID      INT PRIMARY KEY,
    EventName    VARCHAR(100) NOT NULL,
    TournamentID INT,
    EventDate    DATE NOT NULL,
    StartTime    TIME NOT NULL,
    EndTime      TIME NOT NULL,
    VenueID      INT NOT NULL,
    SportID      INT NOT NULL,
    Status       ENUM('Scheduled','Ongoing','Completed','Cancelled') NOT NULL,
    Round        VARCHAR(50),
    CHECK (EndTime > StartTime),
    FOREIGN KEY (TournamentID) REFERENCES Tournament(TournamentID)
        ON DELETE CASCADE ON UPDATE CASCADE,
    FOREIGN KEY (VenueID) REFERENCES Venue(VenueID)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    FOREIGN KEY (SportID) REFERENCES Sport(SportID)
        ON DELETE RESTRICT ON UPDATE CASCADE
);

CREATE TABLE IF NOT EXISTS Participation (
    ParticipationID INT PRIMARY KEY,
    TeamID          INT NOT NULL,
    EventID         INT NOT NULL,
    Score           VARCHAR(50),
    EventRank       INT CHECK (EventRank >= 1),
    Result          ENUM('Win', 'Loss', 'Draw', 'Qualified', 'Eliminated'),
    Remarks         VARCHAR(255),
    UNIQUE (TeamID, EventID),
    FOREIGN KEY (TeamID) REFERENCES Team(TeamID)
        ON DELETE CASCADE ON UPDATE CASCADE,
    FOREIGN KEY (EventID) REFERENCES Event(EventID)
        ON DELETE CASCADE ON UPDATE CASCADE
);

CREATE TABLE IF NOT EXISTS Equipment (
    EquipmentID        INT PRIMARY KEY,
    EquipmentName      VARCHAR(50) NOT NULL,
    TotalQuantity      INT NOT NULL CHECK (TotalQuantity >= 0),
    EquipmentCondition ENUM('New','Good','Fair','Poor') NOT NULL,
    SportID            INT,
    FOREIGN KEY (SportID) REFERENCES Sport(SportID)
        ON DELETE SET NULL ON UPDATE CASCADE
);

CREATE TABLE IF NOT EXISTS PracticeSession (
    SessionID   INT PRIMARY KEY,
    TeamID      INT NOT NULL,
    VenueID     INT NOT NULL,
    SessionDate DATE NOT NULL,
    StartTime   TIME NOT NULL,
    EndTime     TIME NOT NULL,
    CHECK (EndTime > StartTime),
    FOREIGN KEY (TeamID) REFERENCES Team(TeamID)
        ON DELETE CASCADE ON UPDATE CASCADE,
    FOREIGN KEY (VenueID) REFERENCES Venue(VenueID)
        ON DELETE RESTRICT ON UPDATE CASCADE
);


CREATE TABLE IF NOT EXISTS TournamentRegistration (
    RegID        INT NOT NULL,
    TournamentID INT NOT NULL,
    TeamID       INT NOT NULL,
    PRIMARY KEY (RegID),
    UNIQUE KEY uq_tr (TournamentID, TeamID),
    FOREIGN KEY (TournamentID) REFERENCES Tournament(TournamentID)
        ON DELETE CASCADE ON UPDATE CASCADE,
    FOREIGN KEY (TeamID) REFERENCES Team(TeamID)
        ON DELETE CASCADE ON UPDATE CASCADE
);

-- Directory + locators. shard_id is no longer CHECK-limited to 0..2: the
-- cluster can grow through the rebalancer.
CREATE TABLE IF NOT EXISTS member_directory (
    member_id INT PRIMARY KEY,
    shard_id  INT NOT NULL,
    name      VARCHAR(100) NOT NULL,
    role      ENUM('Player','Coach','Admin') NOT NULL,
    email     VARCHAR(100) NOT NULL UNIQUE,
    INDEX idx_member_directory_role_shard (role, shard_id, member_id),
    INDEX idx_member_directory_shard (shard_id, member_id)
);

CREATE TABLE IF NOT EXISTS performance_log_locator (
    log_id    INT PRIMARY KEY,
    member_id INT NOT NULL,
    shard_id  INT NOT NULL,
    INDEX idx_perf_locator_member_shard (member_id, shard_id, log_id)
);

CREATE TABLE IF NOT EXISTS medical_record_locator (
    record_id INT PRIMARY KEY,
    member_id INT NOT NULL,
    shard_id  INT NOT NULL,
    INDEX idx_medical_locator_member_shard (member_id, shard_id, record_id)
);

CREATE TABLE IF NOT EXISTS equipment_issue_locator (
    issue_id  INT PRIMARY KEY,
    member_id INT NOT NULL,
    shard_id  INT NOT NULL,
    INDEX idx_issue_locator_member_shard (member_id, shard_id, issue_id)
);

CREATE TABLE IF NOT EXISTS id_counters (
    entity_name VARCHAR(50) PRIMARY KEY,
    next_id     INT NOT NULL CHECK (next_id >= 1)
);

-- Virtual bucket -> shard placement (directory-based sharding).
CREATE TABLE IF NOT EXISTS shard_map (
    bucket_id  SMALLINT PRIMARY KEY,
    shard_id   INT NOT NULL,
    version    INT NOT NULL DEFAULT 1,
    updated_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    INDEX idx_shard_map_shard (shard_id)
);

-- Durable state of cross-server sagas.
CREATE TABLE IF NOT EXISTS saga_log (
    saga_id    CHAR(36) PRIMARY KEY,
    saga_type  VARCHAR(50) NOT NULL,
    status     ENUM('STARTED','COMPLETED','COMPENSATING','COMPENSATED','FAILED') NOT NULL,
    payload    JSON NOT NULL,
    error      TEXT,
    attempts   INT NOT NULL DEFAULT 0,
    created_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    updated_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    INDEX idx_saga_status_updated (status, updated_at)
);

-- Journal of bucket moves performed by the online rebalancer.
CREATE TABLE IF NOT EXISTS rebalance_log (
    id           BIGINT AUTO_INCREMENT PRIMARY KEY,
    job_id       VARCHAR(16) NOT NULL,
    bucket_id    SMALLINT NOT NULL,
    source_shard INT NOT NULL,
    target_shard INT NOT NULL,
    status       ENUM('DONE','FAILED') NOT NULL,
    rows_moved   INT,
    write_pause_ms DOUBLE,
    duration_ms  DOUBLE,
    detail       TEXT,
    created_at   TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3)
);

-- Secondary indexes (see benchmark/ for before/after EXPLAIN plans).
CREATE INDEX idx_event_sportid_eventdate
    ON Event(SportID, EventDate DESC);

CREATE INDEX idx_event_tournamentid_eventdate
    ON Event(TournamentID, EventDate DESC);

CREATE INDEX idx_participation_team_event
    ON Participation(TeamID, EventID);

CREATE INDEX idx_participation_event_team
    ON Participation(EventID, TeamID);

CREATE INDEX idx_equipment_sportid
    ON Equipment(SportID, EquipmentID);

CREATE INDEX idx_practice_team_date
    ON PracticeSession(TeamID, SessionDate DESC);

