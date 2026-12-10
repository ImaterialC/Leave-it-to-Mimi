-- Stage 3 XUAT replacement-decoding provenance (0004).
-- Additive migration: preserve compatibility with State DBs at 0001–0003.

ALTER TABLE external_files
    ADD COLUMN encoding_hazards_json TEXT NOT NULL DEFAULT '[]';

ALTER TABLE external_keys
    ADD COLUMN has_encoding_hazard INTEGER NOT NULL DEFAULT 0
        CHECK (has_encoding_hazard IN (0, 1));

ALTER TABLE external_regex_rules
    ADD COLUMN has_encoding_hazard INTEGER NOT NULL DEFAULT 0
        CHECK (has_encoding_hazard IN (0, 1));
