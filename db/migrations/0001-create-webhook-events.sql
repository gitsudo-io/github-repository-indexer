-- One row for each webhook delivery that the service received and verified.
-- `delivery_id` is the X-GitHub-Delivery header. GitHub sends a redelivery with the same ID,
-- so the primary key makes the store idempotent.
CREATE TABLE webhook_events (
    delivery_id text PRIMARY KEY,
    target_id   text NOT NULL,       -- X-GitHub-Hook-Installation-Target-ID (the repository ID)
    event       text,                -- X-GitHub-Event
    action      text,                -- "action" in the payload, if there is one
    headers     jsonb NOT NULL,      -- all the headers, names in lower case
    body        bytea NOT NULL,      -- the body, exactly as received
    payload     jsonb,               -- the body as JSON, or NULL if it is not JSON
    received_at timestamptz NOT NULL DEFAULT now(),
    status      text NOT NULL DEFAULT 'received'
                CHECK (status IN ('received', 'processed', 'failed'))
);

CREATE INDEX webhook_events_target_received_idx ON webhook_events (target_id, received_at);

-- For the replay of the events of one repository: the events of a kind, and of an action.
CREATE INDEX webhook_events_target_event_action_idx ON webhook_events (target_id, event, action);
