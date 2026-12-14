# 0005. Plain SQL migrations, append-only

- Status: Accepted
- Date: 2026-12-14

## Context

We need a way to make and change the schema, to apply it in tests and CI, and to see what a database has. We want few dependencies and migrations that a person can read. A database that was migrated must stay known: each person and each environment must be able to tell which changes it has.

## Decision

**Format.** A migration is a plain SQL file, `db/migrations/NNNN-description.sql`, in the order of its number. The script `scripts/migrate-db.py` applies the files that are new, each in a transaction, and records them in a `migrations` table with the size, the modification time and a SHA-1 of the file. No ORM and no migration library.

**Append-only.** We never edit a migration that is applied. Every schema change is a new migration file with the next number. To undo a change, we add a new migration. The script warns (and with `--strict`, fails) when a file that was applied has changed, when a new file sorts before an applied one, or when an applied file is gone. It never applies a changed file again.

**Reset.** The command `uv run scripts/migrate-db.py --reset` drops the database, creates it again and applies all the files. It is only for a start from nothing. The operator must type the exact answer `yes`, and there is no option to skip the question.

## Consequences

- A migration is easy to read, to review and to run by hand. Tests and CI use the same script on an empty database.
- A schema change needs a new file, so there can be many small files. This is the price of a history that stays true.
- A reset deletes `webhook_events`. The events survive only if the file store was on (`INDEXER_SAVE_DELIVERY_FILES=true`), or if GitHub still has the deliveries (about three days). Check this before a reset.
- We have no automatic down migrations. A mistake in a forward migration is fixed by another one.
- Foreign keys are `DEFERRABLE INITIALLY IMMEDIATE`, so the rebuild script can rebuild one table alone, with the checks at the commit.

## Alternatives

- **Alembic or another migration library.** More features (autogenerate, down migrations), and an ORM or metadata to keep. We write raw SQL and want to read it.
- **Edit applied migrations, then reset the database.** It gives fewer files, but each person must reset, and a reset can lose events. It does not work for a database that others use.

## Revisit when

A change needs data work that a plain SQL file cannot do well.
