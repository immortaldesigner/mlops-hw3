CREATE TABLE IF NOT EXISTS accounts (tenant text PRIMARY KEY, payload jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS statuses (tenant_region text, service text, payload jsonb NOT NULL, PRIMARY KEY (tenant_region,service));
CREATE TABLE IF NOT EXISTS tickets (
    id text PRIMARY KEY, owner_id text NOT NULL, tenant text NOT NULL,
    payload jsonb NOT NULL, proposal text UNIQUE, lost_once boolean NOT NULL DEFAULT false
);
CREATE SEQUENCE IF NOT EXISTS ticket_number START WITH 100000;
CREATE TABLE IF NOT EXISTS dialogs (
    owner_id text, dialog text, created timestamptz DEFAULT now(), PRIMARY KEY(owner_id,dialog)
);
CREATE TABLE IF NOT EXISTS requests (
    id text PRIMARY KEY, owner_id text NOT NULL, dialog text NOT NULL,
    state text NOT NULL, trace jsonb NOT NULL, started timestamptz DEFAULT now(),
    FOREIGN KEY(owner_id,dialog) REFERENCES dialogs(owner_id,dialog)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_turn ON requests (owner_id,dialog) WHERE state='running';
CREATE TABLE IF NOT EXISTS messages (
    request_id text REFERENCES requests, role text CHECK(role IN ('user','assistant')),
    content text NOT NULL, PRIMARY KEY(request_id,role)
);
CREATE TABLE IF NOT EXISTS proposals (
    id text PRIMARY KEY, owner_id text NOT NULL, dialog text NOT NULL, content jsonb NOT NULL,
    fingerprint text NOT NULL, state text CHECK(state IN ('draft','expired','approved')),
    client_key text, UNIQUE(owner_id,client_key), FOREIGN KEY(owner_id,dialog) REFERENCES dialogs
);
CREATE UNIQUE INDEX IF NOT EXISTS one_draft ON proposals(owner_id,dialog) WHERE state='draft';
CREATE TABLE IF NOT EXISTS facts (
    owner_id text, key text, version integer NOT NULL, value text, changed timestamptz DEFAULT now(),
    PRIMARY KEY (owner_id,key)
);
CREATE TABLE IF NOT EXISTS memory_index (
    owner_id text, key text, version integer, embedding real[] NOT NULL,
    PRIMARY KEY (owner_id,key,version)
);
