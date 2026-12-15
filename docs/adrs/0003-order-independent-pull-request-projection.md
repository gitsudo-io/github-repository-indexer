# 0003. The pull request projection does not depend on the order of the events

- Status: Accepted
- Date: 2026-12-14

## Context

GitHub does not promise to send deliveries in order. It sends them in parallel. A person can redeliver an old one at any time, and the live projector and the rebuild script both write the same tables. If the last event to arrive always won, an old event could overwrite newer data. A lock around each projection would be slow and would not fix redeliveries.

A `pull_request` event has the whole pull request, and GitHub gives the pull request its own `updated_at`. It moves forward each time the pull request changes. So for a pull request we can tell which of two events is newer.

## Decision

The `pull_requests` row is protected by the `updated_at` of the pull request.

- **The guard.** The upsert changes the row only if the event is not older than the row: `ON CONFLICT (id) DO UPDATE ... WHERE EXCLUDED.updated_at >= pull_requests.updated_at`. The row count is 0 when the event was older. The time is the one that GitHub gives (`pull_request.updated_at`). We do not make our own.
- **Same time is not older.** A redelivery has the same time, so it is applied. It changes nothing, because the content is the same.
- **What belongs to the pull request moves with it.** The links of a pull request to its labels (`pull_request_labels`) are part of its state: the event has the full list. We delete them and write them again, but only when the pull request row was changed. An old event leaves them alone.
- **The rebuild replays in the same order.** It orders the events by the `updated_at` of the pull request, then by `received_at`, then by delivery ID. The newest event is last. For events with the same time, the one that arrived last wins.
- **No locks.** Two events at the same time give the same result in any order. The tests apply the events in every order, and compare the live table with the rebuilt table.

**This rule is for `pull_requests` only.** An `updated_at` column protects a row only if the time in it comes from the thing that the row describes. Other rows have no such time:

- `repository_owners`, `repositories` and `labels` are shared by many pull requests. A `pull_request` event carries a copy of them, but the only time in it is the time of the pull request. The code writes these rows with that time, and with the same `>=` guard. This is a heuristic and not a protection. The time of a pull request says nothing about when a repository was renamed or a label was changed. An event of one pull request can overwrite a newer name that an event of another pull request brought. The row can be wrong until a later event brings the right value.
- The `label` events (a label made, renamed or deleted) and the `repository` events have no time that we can use, so they are saved but not projected.

**A new projection must not copy this rule.** Before we project another kind of data, its ADR says how the projection handles the order of the events: for example a time that the event really has, a version number, or reading the current state from the GitHub API.

## Consequences

- A `pull_requests` row, with its labels, is right whatever the order of arrival and however many redeliveries there are.
- The owner, repository and label rows can be stale, in rare cases (a rename, a changed label color or name). They are corrected by the next event that carries the right values and that is not older than the row. We accept this for the prototype. These rows are for display and for filters, and not the main data.
- The `updated_at` of a shared row is a proxy, and so is its guard. We keep the column and the guard because they are cheap and they make the live table equal to the rebuilt table. We do not trust them for correctness.
- A label that is deleted leaves its row and its links until something cleans them. We have not decided how. The name of a label is not unique in the table, because a label that is deleted and made again has a new ID.
- Two different events with exactly the same time are ordered by arrival. This is rare and we accept it.

## Alternatives

- **Last write wins.** Simple, and wrong for redeliveries and out-of-order events.
- **A version number or a sequence in the event.** GitHub does not give one.
- **Row locks or a queue for each pull request.** More moving parts, and no help for a rebuild.
- **No guard on the shared rows.** The last event would win, and so a redelivery of an old event would undo a newer change. The guard is not perfect but it is better than that.

## Revisit when

We project another kind of data (issues, comments, repository settings), or the stale shared rows cause a visible problem. Then we read the current state from the GitHub API, or we use the time of a kind of event that has one.
