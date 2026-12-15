# 0006. Webhook handling rules

- Status: Superseded by [0007](0007-jobs-in-postgres-and-projection-in-the-job.md)
- Date: 2026-12-14

## Context

The endpoint `POST /webhooks/github` is open to the internet through a tunnel. Anyone can send a request to it. GitHub sends a delivery once and does not send it again by itself when we fail (a person can redeliver it, and GitHub keeps the deliveries for about three days). A webhook that fails after it has lost the payload is a lost event (see [0002](0002-events-are-the-source-of-truth.md)).

## Decision

For each delivery, the endpoint does these steps, in this order:

1. **Check the secret.** If `INDEXER_GITHUB_WEBHOOK_SECRET` is not set, or is empty, the service does not start (`MissingWebhookSecretError` in the `lifespan` hook). If the secret is lost while it runs, the endpoint answers `503`. An empty secret is the same as none: an empty key lets anyone sign a delivery.
2. **Verify the signature.** The header `X-Hub-Signature-256` must equal the HMAC-SHA256 of the raw body, with the secret as the key. We compare in constant time (`hmac.compare_digest`). A missing or bad signature gives `401`, and we save nothing.
3. **Check the headers.** `X-GitHub-Delivery` and `X-GitHub-Hook-Installation-Target-ID` must be there and valid, or the answer is `400`.
4. **Save the delivery before anything else.** The store keeps the headers and the exact body. The Postgres store is idempotent on the delivery ID: a redelivery does not make a second row. If the store fails (for example, Postgres is down), the request fails with `500`, so a person can redeliver it from GitHub.
5. **Check the body.** A body that is not a JSON object gets `400`, after it was saved.
6. **Project.** The live projector updates the tables (see [0003](0003-order-independent-pull-request-projection.md)). **A failing projection never fails the webhook:** the error is in the log with the advice to run `scripts/rebuild-tables.py`, and the answer is still `202`. The delivery is safe, and a new try would not help.
7. **Answer `202`.** A `ping` event gets `{"status": "pong"}`.

The service does not call GitHub in the request. It does no slow work in it.

## Consequences

- A forged delivery cannot change anything: it fails at step 2 before any write.
- We never lose a delivery that passed the signature check, except when step 4 fails. In that case GitHub shows a failure, and the delivery can be sent again.
- A delivery that we cannot read is kept (steps 4 and 5), and we can look at it later.
- The projection runs inside the request. It is one short transaction. If it becomes slow, we move it to a worker. The rules above stay the same.
- A failing projection is quiet for GitHub. Only the log and the state of the tables show it. `webhook_events.status` does not show it yet.
- The signature proves that the sender knows the secret, not that the event is new. An old delivery that someone captured can be sent again. This changes nothing, because the store is idempotent and the pull request projection ignores old events. We accept it.

## Alternatives

- **Verify the signature after parsing the body.** The parser would run on data that we do not trust yet.
- **Answer `500` when the projection fails.** It would make GitHub show a failure for an event that we have, and a redelivery would not help.
- **Put the delivery on a queue and answer at once.** The right design if the projection gets slow. For now the queue would be more parts for no gain.

## Revisit when

The projection takes more than a few hundred milliseconds, or we move from a repository webhook to a GitHub App (the signature rules and the headers can then change).
