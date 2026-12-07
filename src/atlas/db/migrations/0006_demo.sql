-- for a public demo: what questions have cost per day, so a daily budget holds
-- across restarts
create table spend (
    day     date primary key,
    dollars numeric not null default 0
);

-- answers kept so the same question asked again costs nothing
create table saved_answers (
    repo_id    bigint not null references repos (id) on delete cascade,
    question   text not null,  -- lowercased, spaces collapsed
    mode       text not null,
    indexed_at timestamptz,    -- the index the answer was made from
    events     jsonb not null, -- the stream's events in order, the answer last
    created_at timestamptz not null default now(),
    primary key (repo_id, question, mode)
);
