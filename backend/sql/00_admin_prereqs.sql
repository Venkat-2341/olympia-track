-- Run this once as a MySQL admin user (e.g. root), not as olympia_app.
-- It prepares databases and grants required privileges for bootstrap scripts.

CREATE DATABASE IF NOT EXISTS olympia_auth;
CREATE DATABASE IF NOT EXISTS olympia_track;
CREATE DATABASE IF NOT EXISTS olympia_track_legacy;
CREATE DATABASE IF NOT EXISTS olympia_track_shard_0;
CREATE DATABASE IF NOT EXISTS olympia_track_shard_1;
CREATE DATABASE IF NOT EXISTS olympia_track_shard_2;

GRANT ALL PRIVILEGES ON olympia_auth.* TO 'olympia_app'@'localhost';
GRANT ALL PRIVILEGES ON olympia_track.* TO 'olympia_app'@'localhost';
GRANT ALL PRIVILEGES ON olympia_track_legacy.* TO 'olympia_app'@'localhost';
GRANT ALL PRIVILEGES ON olympia_track_shard_0.* TO 'olympia_app'@'localhost';
GRANT ALL PRIVILEGES ON olympia_track_shard_1.* TO 'olympia_app'@'localhost';
GRANT ALL PRIVILEGES ON olympia_track_shard_2.* TO 'olympia_app'@'localhost';

FLUSH PRIVILEGES;

-- If binary logging is enabled, trigger creation by non-SUPER users may fail with ERROR 1419.
-- Preferred: enable this once globally (admin-only).
SET GLOBAL log_bin_trust_function_creators = 1;
