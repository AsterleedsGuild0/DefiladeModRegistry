CREATE TABLE sessions(id TEXT PRIMARY KEY, owner TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE INDEX session_expiry ON sessions(expires);
CREATE TABLE requests(owner TEXT, operation TEXT, nonce TEXT, digest TEXT, created INTEGER, result TEXT, PRIMARY KEY(owner, operation, nonce));
CREATE INDEX recent_requests ON requests(owner, created);
CREATE INDEX request_expiry ON requests(created);
CREATE TABLE jobs(id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, bytes INTEGER NOT NULL, created INTEGER NOT NULL, data TEXT NOT NULL, parent TEXT UNIQUE);
CREATE INDEX recent_jobs ON jobs(owner, created);
CREATE UNIQUE INDEX pending_mod ON jobs(json_extract(data,'$.modId')) WHERE kind='submission' AND status IN ('creating','review');
