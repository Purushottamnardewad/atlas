-- TypeScript has declarations Python does not: interfaces, type aliases, enums.

alter table symbols drop constraint symbols_kind_check;
alter table symbols add constraint symbols_kind_check
    check (kind in ('module', 'class', 'function', 'method', 'interface', 'type', 'enum'));
