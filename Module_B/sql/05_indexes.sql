USE olympia_track;

DROP INDEX IF EXISTS idx_event_sportid_eventdate ON Event;
DROP INDEX IF EXISTS idx_event_tournamentid_eventdate ON Event;
DROP INDEX IF EXISTS idx_participation_team_event ON Participation;
DROP INDEX IF EXISTS idx_participation_event_team ON Participation;
DROP INDEX IF EXISTS idx_equipment_sportid ON Equipment;
DROP INDEX IF EXISTS idx_practice_team_date ON PracticeSession;
DROP INDEX IF EXISTS idx_member_directory_role_shard ON member_directory;
DROP INDEX IF EXISTS idx_member_directory_shard ON member_directory;
DROP INDEX IF EXISTS idx_perf_locator_member_shard ON performance_log_locator;
DROP INDEX IF EXISTS idx_medical_locator_member_shard ON medical_record_locator;
DROP INDEX IF EXISTS idx_issue_locator_member_shard ON equipment_issue_locator;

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

CREATE INDEX idx_member_directory_role_shard
    ON member_directory(role, shard_id, member_id);

CREATE INDEX idx_member_directory_shard
    ON member_directory(shard_id, member_id);

CREATE INDEX idx_perf_locator_member_shard
    ON performance_log_locator(member_id, shard_id, log_id);

CREATE INDEX idx_medical_locator_member_shard
    ON medical_record_locator(member_id, shard_id, record_id);

CREATE INDEX idx_issue_locator_member_shard
    ON equipment_issue_locator(member_id, shard_id, issue_id);

USE olympia_track_shard_0;

DROP INDEX IF EXISTS idx_member_role ON Member;
DROP INDEX IF EXISTS idx_teammember_memberid_teamid ON TeamMember;
DROP INDEX IF EXISTS idx_teammember_teamid_memberid ON TeamMember;
DROP INDEX IF EXISTS idx_perflog_member_date ON PerformanceLog;
DROP INDEX IF EXISTS idx_medical_member_date ON MedicalRecord;
DROP INDEX IF EXISTS idx_eqissue_return_eq_qty ON EquipmentIssue;
DROP INDEX IF EXISTS idx_eqissue_member_date ON EquipmentIssue;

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

USE olympia_track_shard_1;

DROP INDEX IF EXISTS idx_member_role ON Member;
DROP INDEX IF EXISTS idx_teammember_memberid_teamid ON TeamMember;
DROP INDEX IF EXISTS idx_teammember_teamid_memberid ON TeamMember;
DROP INDEX IF EXISTS idx_perflog_member_date ON PerformanceLog;
DROP INDEX IF EXISTS idx_medical_member_date ON MedicalRecord;
DROP INDEX IF EXISTS idx_eqissue_return_eq_qty ON EquipmentIssue;
DROP INDEX IF EXISTS idx_eqissue_member_date ON EquipmentIssue;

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

USE olympia_track_shard_2;

DROP INDEX IF EXISTS idx_member_role ON Member;
DROP INDEX IF EXISTS idx_teammember_memberid_teamid ON TeamMember;
DROP INDEX IF EXISTS idx_teammember_teamid_memberid ON TeamMember;
DROP INDEX IF EXISTS idx_perflog_member_date ON PerformanceLog;
DROP INDEX IF EXISTS idx_medical_member_date ON MedicalRecord;
DROP INDEX IF EXISTS idx_eqissue_return_eq_qty ON EquipmentIssue;
DROP INDEX IF EXISTS idx_eqissue_member_date ON EquipmentIssue;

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

USE olympia_auth;

DROP INDEX IF EXISTS idx_audit_logid_asc ON audit_log;

CREATE INDEX idx_audit_logid_asc
    ON audit_log(log_id ASC);
