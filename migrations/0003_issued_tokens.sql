-- Issued access tokens and authorization codes (crf04/statsplus#272).
--
-- Before these tables they lived in one process's memory, so every deploy or
-- restart rejected every access token already handed out and every connected
-- client got a 401. Each row is keyed by the sha256 hex of the token or code
-- (never the value itself) and goes with its grant: deleting a grant (sign-in
-- revoked, refresh token revoked) deletes every token and code minted for it.
-- Expired rows are rejected on read and purged by the provider.
CREATE TABLE IF NOT EXISTS access_tokens (
    token_hash  TEXT PRIMARY KEY,                                        -- sha256 hex of the access token
    grant_id    UUID NOT NULL REFERENCES grants (id) ON DELETE CASCADE,
    client_id   TEXT NOT NULL,
    scopes      TEXT NOT NULL,                                           -- space-separated
    resource    TEXT,                                                    -- RFC 8707 resource the token is for
    uid         TEXT NOT NULL,                                           -- Firebase uid, the token's subject
    expires_at  TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS access_tokens_grant_id_idx ON access_tokens (grant_id);
CREATE INDEX IF NOT EXISTS access_tokens_expires_at_idx ON access_tokens (expires_at);

CREATE TABLE IF NOT EXISTS authorization_codes (
    code_hash                         TEXT PRIMARY KEY,                  -- sha256 hex of the code
    grant_id                          UUID NOT NULL REFERENCES grants (id) ON DELETE CASCADE,
    client_id                         TEXT NOT NULL,
    scopes                            TEXT NOT NULL,                     -- space-separated
    resource                          TEXT,
    uid                               TEXT NOT NULL,                     -- Firebase uid, the code's subject
    code_challenge                    TEXT NOT NULL,                     -- PKCE S256 challenge
    redirect_uri                      TEXT NOT NULL,
    redirect_uri_provided_explicitly  BOOLEAN NOT NULL,
    encrypted_initial_refresh_token   BYTEA NOT NULL,                    -- Fernet-encrypted; the grant holds its hash
    expires_at                        TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS authorization_codes_grant_id_idx ON authorization_codes (grant_id);
CREATE INDEX IF NOT EXISTS authorization_codes_expires_at_idx ON authorization_codes (expires_at);
