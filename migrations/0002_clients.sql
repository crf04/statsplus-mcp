-- DCR clients: one row per client registered via Dynamic Client Registration
-- (crf04/statsplus-mcp#3 review round 1, R1).
--
-- The SDK's authorization-server routes register a client (Claude's connector)
-- once and expect `get_client` to find it again on every later `/authorize` and
-- `/token` call, including a refresh months later. Before this table, that
-- registration lived only in the provider's in-memory dict, so a deploy or
-- restart forgot every `client_id`: the next refresh from an already
-- signed-in viewer got `invalid_client`, not just a fresh sign-in prompt.
--
-- The full RFC 7591 client-information response (`OAuthClientInformationFull`)
-- is stored as one JSON document rather than modeled column by column: the SDK
-- owns that shape, and a field it adds later should not require a migration
-- here.
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id   TEXT PRIMARY KEY,
    data        JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
