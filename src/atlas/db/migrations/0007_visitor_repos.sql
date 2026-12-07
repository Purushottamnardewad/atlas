-- repositories visitors added to a public demo, and who added them. each
-- visitor sees their own, and they are removed a while after the last add
create table visitor_repos (
    repo_id  bigint not null references repos (id) on delete cascade,
    visitor  text not null,
    added_at timestamptz not null default now(),
    primary key (repo_id, visitor)
);
