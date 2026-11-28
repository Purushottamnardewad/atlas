-- Parsed code and the graph built from it.
--
-- files / symbols / imports / refs are what the parser saw in one file and are
-- replaced per file when its content changes. edges is derived from all of them
-- together and gets rebuilt after every index run.

create table repos (
    id          bigserial primary key,
    name        text not null unique,
    root_path   text not null unique,
    head_commit text,
    indexed_at  timestamptz
);

create table files (
    id         bigserial primary key,
    repo_id    bigint not null references repos (id) on delete cascade,
    path       text not null,
    language   text not null,
    module     text not null,
    blob_sha   text not null,
    line_count integer not null,
    has_errors boolean not null default false,
    unique (repo_id, path)
);

create table symbols (
    id             bigserial primary key,
    repo_id        bigint not null references repos (id) on delete cascade,
    file_id        bigint not null references files (id) on delete cascade,
    parent_id      bigint references symbols (id) on delete cascade,
    kind           text not null check (kind in ('module', 'class', 'function', 'method')),
    name           text not null,
    qualified_name text not null,
    start_line     integer not null,
    end_line       integer not null,
    signature      text,
    docstring      text
);

create index symbols_repo_qualified_name on symbols (repo_id, qualified_name);
create index symbols_repo_name on symbols (repo_id, name);
create index symbols_file on symbols (file_id);
create index symbols_parent on symbols (parent_id);

-- one row per name an import statement binds
create table imports (
    id       bigserial primary key,
    repo_id  bigint not null references repos (id) on delete cascade,
    file_id  bigint not null references files (id) on delete cascade,
    scope_id bigint not null references symbols (id) on delete cascade,
    module   text not null,
    name     text,
    alias    text,
    is_star  boolean not null default false,
    line     integer not null
);

create index imports_file on imports (file_id);
create index imports_scope on imports (scope_id);

-- call sites, decorators and base classes exactly as written, before resolution
create table refs (
    id            bigserial primary key,
    repo_id       bigint not null references repos (id) on delete cascade,
    file_id       bigint not null references files (id) on delete cascade,
    scope_id      bigint not null references symbols (id) on delete cascade,
    kind          text not null check (kind in ('call', 'decorator', 'inherit')),
    expr          text not null,
    receiver_type text,
    line          integer not null
);

create index refs_file on refs (file_id);
create index refs_scope on refs (scope_id);

create table edges (
    id         bigserial primary key,
    repo_id    bigint not null references repos (id) on delete cascade,
    kind       text not null check (kind in ('imports', 'calls', 'inherits')),
    src_id     bigint not null references symbols (id) on delete cascade,
    dst_id     bigint not null references symbols (id) on delete cascade,
    line       integer not null,
    confidence text not null check (confidence in ('high', 'medium', 'low'))
);

create index edges_dst on edges (dst_id, kind);
create index edges_src on edges (src_id, kind);
create index edges_repo on edges (repo_id);
