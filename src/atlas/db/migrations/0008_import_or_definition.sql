-- a name that is imported in a `try` or an `if` and defined in the other arm.
-- the resolver needs to know, because then a use of it can mean either one.

alter table refs drop constraint refs_kind_check;
alter table refs add constraint refs_kind_check
    check (kind in ('call', 'decorator', 'inherit', 'use', 'attr', 'returns', 'either'));
