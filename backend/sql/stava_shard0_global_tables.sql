-- Run this only on shard 0:
-- mysql -h 10.0.116.184 -P 3307 -u Stava -p Stava < backend/sql/stava_shard0_global_tables.sql
--
-- This creates auth + non-sharded/global tables inside the Stava database.
-- It does not create databases or users.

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
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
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

CREATE TABLE IF NOT EXISTS direct_modification_log (
    id           BIGINT AUTO_INCREMENT PRIMARY KEY,
    detected_at  TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    db_user      VARCHAR(100) NOT NULL,
    table_name   VARCHAR(100) NOT NULL,
    operation    ENUM('INSERT','UPDATE','DELETE') NOT NULL,
    row_key      VARCHAR(255),
    details      TEXT
);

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

INSERT INTO Sport VALUES
(1, 'Athletics',  'Individual', NULL),
(2, 'Football',   'Team',       11),
(3, 'Badminton',  'Dual',       2),
(4, 'Cricket',    'Team',       11),
(5, 'Basketball', 'Team',       5),
(6, 'Tennis',     'Dual',       2),
(7, 'Volleyball', 'Team',       6),
(8, 'Swimming',   'Individual', NULL)
ON DUPLICATE KEY UPDATE SportName = VALUES(SportName);

INSERT INTO Venue VALUES
(1, 'Main Athletic Track',   'Central Sports Complex, IITGN', 2000, 'Synthetic'),
(2, 'Football Ground',       'North Campus, IITGN',           3000, 'Natural Grass'),
(3, 'Indoor Badminton Hall', 'Sports Block A, IITGN',         500,  'Wooden'),
(4, 'Cricket Stadium',       'East Campus, IITGN',            5000, 'Natural Grass'),
(5, 'Basketball Court',      'Sports Block B, IITGN',         800,  'Concrete'),
(6, 'Tennis Courts',         'South Campus, IITGN',           400,  'Clay'),
(7, 'Volleyball Arena',      'Sports Block A, IITGN',         600,  'Wooden'),
(8, 'Swimming Pool Complex', 'Aquatic Center, IITGN',         300,  'Tile')
ON DUPLICATE KEY UPDATE VenueName = VALUES(VenueName);

INSERT INTO Tournament VALUES
(1, 'Winter Sports Championship', '2025-02-01', '2025-02-28', 'Internal college championship', 'Completed'),
(2, 'Inter-IIT Sports Meet',      '2025-03-01', '2025-03-20', 'Annual inter-college meet', 'Ongoing'),
(3, 'Summer Aquatics League',     '2025-04-01', '2025-04-15', 'Swimming and water sports', 'Upcoming')
ON DUPLICATE KEY UPDATE TournamentName = VALUES(TournamentName);

INSERT INTO Team VALUES
(1,  'Thunder Sprinters', 9, 3, 1, '2024-08-15'),
(2,  'Shuttle Stars',    9, 6, 3, '2024-08-20'),
(3,  'IITGN FC Alpha',   9, 7, 2, '2024-08-10')
ON DUPLICATE KEY UPDATE TeamName = VALUES(TeamName);

INSERT INTO Equipment VALUES
(1,  'Football',          20, 'Good', 2),
(2,  'Badminton Racket',  15, 'Good', 3),
(3,  'Shuttlecock Box',   30, 'New',  3),
(4,  'Cricket Bat',       10, 'Good', 4),
(5,  'Basketball',        12, 'Good', 5)
ON DUPLICATE KEY UPDATE EquipmentName = VALUES(EquipmentName);

-- Demo admin user.
-- Username: vikram_admin
-- Password: admin123
INSERT INTO users (username, password_hash, role, member_id, is_active)
VALUES
('vikram_admin', '$2b$12$bhbPO9.SFG87rECtLCCV3uXeb91Ujdmsv/rdcinl0qpUENlbThmyK', 'Admin', 9, TRUE)
ON DUPLICATE KEY UPDATE
    password_hash = VALUES(password_hash),
    role = VALUES(role),
    member_id = VALUES(member_id),
    is_active = TRUE;

INSERT INTO id_counters (entity_name, next_id) VALUES
('MemberID', 21),
('LogID', 21),
('RecordID', 21),
('IssueID', 21)
ON DUPLICATE KEY UPDATE
    next_id = GREATEST(next_id, VALUES(next_id));
