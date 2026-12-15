# 0005. Plain SQL migrations, edited in place while we can reset

- Status: Draft
- Date: 2026-12-14

## Context

We need a way to make and change the schema, to apply it in tests and CI, and to see what a database has. We want few dependencies and migrations that a person can read. At the same time, the data model is still changing quickly: in the first days we added columns and tables to migrations that we had applied the day before. A new migration for each of these would leave a trail of tiny files for no gain, because the only database is the developer's, and it can be rebuilt from the events (see [0002](0002-events-are-the-source-of-truth.md)).

## Decision

**Format.** A migration is a plain SQL file, `db/migrations/NNNN-description.sql`, in the order of its number. The script `scripts/migrate-db.py` applies the files that are new, each in a transaction, and records them in a `migrations` table with the size, the modification time and a SHA-256 of the file. No ORM and no migration library.

**Forward only.** To undo a change, we add a new migration. The script warns (and with `--strict`, fails) when a file that was applied has changed, when a new file sorts before an applied one, or when an applied file is gone. It never applies a changed file again.

**The prototype exception.** While the database can be reset, we may edit a migration that is applied, and we do not add a migration for each change. The steps are: edit the file, run `uv run scripts/migrate-db.py --reset` (the operator types `yes`), load the saved deliveries with `scripts/local-redelivery.py`, and run `scripts/rebuild-tables.py --all`. We did this for migrations `0001` to `0004`, and we renumbered `0003` and `0004` when the labels table came before the pull requests table.

**When the exception ends.** It ends when a database exists that we cannot reset: one that others use, one that is deployed, or one that has events that are not in the saved files. From then on, an applied migration is never edited. Whoever makes that database must write a new ADR that supersedes this part, and must tell the team.

## Consequences

- A migration is easy to read, to review and to run by hand. Tests and CI use the same script on an empty database.
- While the exception is on, every change to a migration needs a reset by each developer. A pull request that does this says so. The `--reset` command drops the database, so it asks for confirmation and has no option to skip it.
- A reset deletes `webhook_events`. The events survive only if the file store was on (`INDEXER_SAVE_DELIVERY_FILES=true`), or if GitHub still has the deliveries (about three days). Check this before a reset.
- We have no automatic down migrations. A mistake in a forward migration is fixed by another one.
- Foreign keys are `DEFERRABLE INITIALLY IMMEDIATE`, so the rebuild script can rebuild one table alone, with the checks at the commit.

## Alternatives

- **Alembic or another migration library.** More features (autogenerate, down migrations), and an ORM or metadata to keep. We write raw SQL and want to read it.
- **Never edit an applied migration.** The safest rule, and the right one once a database is shared. During the prototype it gives many small files and no real protection.

## Revisit when

The exception ends (see above), or a change needs data work that a plain SQL file cannot do well.
