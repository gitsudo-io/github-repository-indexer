-- How common each word is in the issues and pull requests of a repository, for TF-IDF and to
-- look for stop words.
--
-- `word` is a lexeme of the `tsv` columns. `ndoc` is the number of items that have it, and
-- `nentry` the number of times that it occurs. `word_stats_repositories` has the number of items
-- that were counted (the N of the IDF) and the time of the count.
--
-- The counts are a snapshot: `scripts/refresh-word-stats.py` makes them again. There is no
-- foreign key, so a rebuild of the tables is not blocked.

CREATE TABLE word_stats_repositories (
    repository_id bigint PRIMARY KEY,
    documents     integer NOT NULL,
    refreshed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE word_stats (
    repository_id bigint NOT NULL,
    word          text NOT NULL,
    ndoc          integer NOT NULL,
    nentry        integer NOT NULL,
    PRIMARY KEY (repository_id, word)
);

CREATE INDEX word_stats_ndoc_idx ON word_stats (repository_id, ndoc DESC);
