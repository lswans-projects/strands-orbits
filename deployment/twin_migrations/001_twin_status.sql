CREATE SCHEMA IF NOT EXISTS twin;

REVOKE ALL ON SCHEMA twin FROM PUBLIC;

GRANT USAGE ON SCHEMA twin TO "orbits_dba", "orbits_agent";

CREATE TABLE IF NOT EXISTS twin."satellite_status" ("satellite_id" text PRIMARY KEY, "version" bigint NOT NULL CHECK ("version" >= 0), "mode" text, "battery_percent" double precision, "storage_gb" double precision, "image_count" bigint CHECK ("image_count" >= 0), "last_confirmed_command_id" text, "status_updated_at" timestamptz, "model" text, "tle_epoch" timestamptz, "tle_age_hours" double precision, "error_range_low_km" double precision, "error_range_high_km" double precision, "source" text NOT NULL, "uncertain" boolean NOT NULL DEFAULT false, "data_tag" text NOT NULL DEFAULT 'ITAR' CHECK ("data_tag" IN ('PUBLIC', 'INTERNAL', 'ITAR')));

ALTER TABLE twin."satellite_status" OWNER TO "orbits_dba";

REVOKE ALL ON twin."satellite_status" FROM PUBLIC, "orbits_agent";

GRANT SELECT, INSERT, UPDATE, DELETE ON twin."satellite_status" TO "orbits_dba";

CREATE OR REPLACE VIEW twin."satellite_status_agent" WITH (security_barrier = true) AS SELECT "satellite_id", "version", "mode", "battery_percent", "storage_gb", "image_count", "last_confirmed_command_id", "status_updated_at", "model", "tle_epoch", "tle_age_hours", "error_range_low_km", "error_range_high_km", "source", "uncertain" FROM twin."satellite_status" WHERE "data_tag" IN ('PUBLIC', 'INTERNAL');

ALTER VIEW twin."satellite_status_agent" OWNER TO "orbits_dba";

REVOKE ALL ON twin."satellite_status_agent" FROM PUBLIC, "orbits_agent";

GRANT SELECT ON twin."satellite_status_agent" TO "orbits_agent";

CREATE TABLE IF NOT EXISTS twin."applied_commands" ("command_id" text PRIMARY KEY, "satellite_id" text NOT NULL, "applied_at" timestamptz NOT NULL, "data_tag" text NOT NULL DEFAULT 'ITAR' CHECK ("data_tag" IN ('PUBLIC', 'INTERNAL', 'ITAR')));

ALTER TABLE twin."applied_commands" OWNER TO "orbits_dba";

REVOKE ALL ON twin."applied_commands" FROM PUBLIC, "orbits_agent";

GRANT SELECT, INSERT, UPDATE, DELETE ON twin."applied_commands" TO "orbits_dba";

CREATE OR REPLACE VIEW twin."applied_commands_agent" WITH (security_barrier = true) AS SELECT "command_id", "satellite_id", "applied_at" FROM twin."applied_commands" WHERE "data_tag" IN ('PUBLIC', 'INTERNAL');

ALTER VIEW twin."applied_commands_agent" OWNER TO "orbits_dba";

REVOKE ALL ON twin."applied_commands_agent" FROM PUBLIC, "orbits_agent";

GRANT SELECT ON twin."applied_commands_agent" TO "orbits_agent";
