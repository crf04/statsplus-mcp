-- Grants: the MCP's own record of a signed-in viewer (crf04/statsplus-mcp#3).
--
-- One row per Firebase sign-in through the MCP's OAuth authorization server. It
-- is not the backend database and not Redis: it holds the durable credential
-- (an encrypted Firebase refresh token) and the current, rotating MCP refresh
-- token (hashed, never stored in the clear). Losing this table signs every
-- viewer out.
CREATE TABLE IF NOT EXISTS grants (
    id                       UUID PRIMARY KEY,
    uid                      TEXT NOT NULL,             -- Firebase uid
    client_id                TEXT NOT NULL,             -- the registered OAuth client this grant was issued to
    scopes                   TEXT NOT NULL,              -- space-separated, e.g. "statsplus.read"
    resource                 TEXT,                       -- RFC 8707 resource indicator the grant was bound to
    encrypted_refresh_token  BYTEA NOT NULL,             -- Fernet-encrypted Firebase refresh token
    refresh_token_hash       TEXT NOT NULL UNIQUE,       -- sha256 hex of the current MCP refresh token
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at                TIMESTAMPTZ NOT NULL       -- rolling 30-day idle expiry; renewed on each refresh
);

CREATE INDEX IF NOT EXISTS grants_refresh_token_hash_idx ON grants (refresh_token_hash);
CREATE INDEX IF NOT EXISTS grants_uid_idx ON grants (uid);
