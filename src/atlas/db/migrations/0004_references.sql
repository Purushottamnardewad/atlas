-- References that aren't calls, the facts used to infer types, and a content
-- hash on chunks so embeddings can survive a re-index.

alter table refs drop constraint refs_kind_check;
alter table refs add constraint refs_kind_check
    check (kind in ('call', 'decorator', 'inherit', 'use', 'attr', 'returns'));

alter table edges drop constraint edges_kind_check;
alter table edges add constraint edges_kind_check
    check (kind in ('imports', 'calls', 'inherits', 'references'));

-- hash of exactly the text that gets embedded (see embedding_text in the code).
-- when a file is re-parsed its chunks are replaced, and any new chunk with the
-- same hash as an old one takes over that chunk's vectors
alter table chunks add column content_hash text;

update chunks c
set content_hash = md5(f.path || E'\n' || s.kind || ' ' || s.qualified_name || E'\n\n' || c.text)
from symbols s, files f
where s.id = c.symbol_id and f.id = c.file_id;

alter table chunks alter column content_hash set not null;
