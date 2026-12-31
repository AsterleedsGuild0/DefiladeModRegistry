ALTER TABLE requests ADD COLUMN claim TEXT;
ALTER TABLE requests ADD COLUMN deadline INTEGER NOT NULL DEFAULT 0;
ALTER TABLE requests ADD COLUMN jobId TEXT;
DROP INDEX pending_mod;
CREATE UNIQUE INDEX pending_mod ON jobs(json_extract(data,'$.modId')) WHERE kind='submission' AND status IN ('creating','proposing','review','reviewing');
