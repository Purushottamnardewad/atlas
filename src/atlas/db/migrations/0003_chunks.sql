-- Searchable text.
--
-- chunks holds the text of each symbol (split when long). chunk_terms is an
-- inverted index over it for keyword search: one row per distinct term in a
-- chunk. embeddings holds one vector per chunk per embedding model.

-- bumped by the indexer when what it stores per file changes, so that an old
-- index is rebuilt instead of being silently half-empty
alter table repos add column index_version integer not null default 0;

create table chunks (
    id           bigserial primary key,
    repo_id      bigint not null references repos (id) on delete cascade,
    file_id      bigint not null references files (id) on delete cascade,
    symbol_id    bigint not null references symbols (id) on delete cascade,
    ordinal      integer not null,
    start_line   integer not null,
    end_line     integer not null,
    -- every line in text, in order. not always consecutive: nested definitions
    -- are cut out of their parent's chunk
    line_numbers integer[] not null,
    text         text not null,
    token_count  integer not null,
    is_test      boolean not null
);

create index chunks_repo on chunks (repo_id) include (token_count);
create index chunks_file on chunks (file_id);
create index chunks_symbol on chunks (symbol_id);

create table chunk_terms (
    repo_id  bigint not null,
    term     text not null,
    chunk_id bigint not null references chunks (id) on delete cascade,
    tf       integer not null,
    primary key (repo_id, term, chunk_id)
);

create index chunk_terms_chunk on chunk_terms (chunk_id);

-- the vector column has no fixed size so different models can share the
-- table. each model gets its own index, created when it is first used
create table embeddings (
    chunk_id  bigint not null references chunks (id) on delete cascade,
    repo_id   bigint not null,
    model     text not null,
    embedding vector not null,
    primary key (chunk_id, model)
);

create index embeddings_repo_model on embeddings (repo_id, model);
