-- HedgeFund cloud sync store: the Supabase copy of the local SQLite state
-- (wealth records, portfolio snapshots, paper-trading ledger, engine state),
-- kept so David's RPi4 can pull the dataset down and push changes back later.
--
-- One dataset is one `owner` uuid (see backend/app/hfsync.py — the dataset id
-- is a fixed uuid, not a signed-in user). Every device that touches the same
-- HedgeFund data (the VM, the Pi, a workstation) reads and writes the same
-- owner's records through hf_sync_push / hf_sync_pull, which are the only
-- access path: the tables keep row-level security on with no policies, so the
-- publishable/anon keys cannot reach them at all, and the functions refuse
-- every role but service_role. The service key never leaves the machines
-- that sync; it is not for the browser.
--
-- Concurrency: the server assigns revisions, never device clocks. A push op
-- carries the revision the writer last saw (`base`); a write against a stale
-- base comes back as a conflict with the server's copy instead of silently
-- losing the newer write. Applied op ids are remembered for 30 days, so a
-- retried push after a lost response returns the first answer instead of
-- writing twice.

create table public.hf_sync_owners (
  owner uuid primary key,
  rev bigint not null default 0,
  label text,
  created_at timestamptz not null default now()
);

create table public.hf_sync_records (
  owner uuid not null references public.hf_sync_owners (owner) on delete cascade,
  -- the local table the record came from (institutions, holdings, trades, ...),
  -- or a pseudo-kind like 'paper_account' / 'engine_state' that has no table
  kind text not null check (kind ~ '^[a-z][a-z0-9_]{0,63}$'),
  id text not null check (char_length(id) between 1 and 100),
  rev bigint not null,
  -- null marks a deletion, kept so an old device cannot bring the record back
  data jsonb check (data is null or (jsonb_typeof(data) = 'object' and pg_column_size(data) <= 524288)),
  updated_at timestamptz not null default now(),
  primary key (owner, kind, id)
);

create index hf_sync_records_owner_rev on public.hf_sync_records (owner, rev);

create table public.hf_sync_ops (
  owner uuid not null references public.hf_sync_owners (owner) on delete cascade,
  op_id uuid not null,
  rev bigint not null,
  created_at timestamptz not null default now(),
  primary key (owner, op_id)
);

alter table public.hf_sync_owners enable row level security;
alter table public.hf_sync_records enable row level security;
alter table public.hf_sync_ops enable row level security;

revoke all on public.hf_sync_owners, public.hf_sync_records, public.hf_sync_ops
  from public, anon, authenticated;

create or replace function public.hf_sync_require_access()
returns void
language plpgsql
set search_path = ''
as $$
begin
  -- service_role only: these records are whole-database state, not per-user
  -- rows, and devices authenticate with the service key, not a user login
  if auth.role() is distinct from 'service_role' then
    raise exception 'hedgefund sync is service-role only' using errcode = '42501';
  end if;
end;
$$;

-- ops: [{ "op": uuid, "kind": text, "id": text, "base": bigint | null, "data": object | null }]
-- Returns one result per op, in order: { "op", "status": "applied", "rev" } or
-- { "op", "status": "conflict", "rev", "data" } with the server's existing copy.
create or replace function public.hf_sync_push(dataset uuid, ops jsonb)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  op jsonb;
  this_op uuid;
  existing public.hf_sync_records%rowtype;
  next_rev bigint;
  base bigint;
  results jsonb := '[]'::jsonb;
  done_rev bigint;
begin
  perform public.hf_sync_require_access();
  if jsonb_typeof(ops) <> 'array' or jsonb_array_length(ops) > 200 then
    raise exception 'ops must be an array of at most 200 operations' using errcode = '22023';
  end if;

  insert into public.hf_sync_owners (owner) values (dataset) on conflict (owner) do nothing;
  -- one push per dataset at a time, so revisions become visible in the order they were assigned
  select rev into next_rev from public.hf_sync_owners where owner = dataset for update;

  for op in select * from jsonb_array_elements(ops) loop
    this_op := (op ->> 'op')::uuid;
    if coalesce(op ->> 'kind', '') !~ '^[a-z][a-z0-9_]{0,63}$'
       or coalesce(op ->> 'id', '') = ''
       or char_length(op ->> 'id') > 100 then
      raise exception 'invalid operation' using errcode = '22023';
    end if;
    if op -> 'data' is not null and jsonb_typeof(op -> 'data') not in ('object', 'null') then
      raise exception 'invalid operation data' using errcode = '22023';
    end if;

    select o.rev into done_rev from public.hf_sync_ops o where o.owner = dataset and o.op_id = this_op;
    if found then
      results := results || jsonb_build_object('op', this_op, 'status', 'applied', 'rev', done_rev);
      continue;
    end if;

    base := nullif(op ->> 'base', '')::bigint;
    select * into existing from public.hf_sync_records r
      where r.owner = dataset and r.kind = op ->> 'kind' and r.id = op ->> 'id';
    if (not found and base is null) or (found and existing.rev = base) then
      next_rev := next_rev + 1;
      insert into public.hf_sync_records as r (owner, kind, id, rev, data, updated_at)
      values (dataset, op ->> 'kind', op ->> 'id', next_rev, nullif(op -> 'data', 'null'::jsonb), now())
      on conflict (owner, kind, id) do update
        set rev = excluded.rev, data = excluded.data, updated_at = excluded.updated_at;
      insert into public.hf_sync_ops (owner, op_id, rev) values (dataset, this_op, next_rev);
      results := results || jsonb_build_object('op', this_op, 'status', 'applied', 'rev', next_rev);
    else
      results := results || jsonb_build_object(
        'op', this_op, 'status', 'conflict',
        'rev', case when found then existing.rev end,
        'data', case when found then existing.data end
      );
    end if;
  end loop;

  update public.hf_sync_owners set rev = next_rev where owner = dataset;
  delete from public.hf_sync_ops where owner = dataset and created_at < now() - interval '30 days';
  return results;
end;
$$;

-- Pages of records changed since `after_rev`, oldest first, so a device can
-- catch up from its last-seen revision without refetching the dataset.
create or replace function public.hf_sync_pull(dataset uuid, after_rev bigint, page_size integer)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform public.hf_sync_require_access();
  if after_rev is null or after_rev < 0 or page_size is null or page_size not between 1 and 500 then
    raise exception 'invalid page' using errcode = '22023';
  end if;
  return (
    select coalesce(jsonb_agg(to_jsonb(r) order by r.rev), '[]'::jsonb)
    from (
      select kind, id, rev, data, updated_at from public.hf_sync_records
      where owner = dataset and rev > after_rev
      order by rev limit page_size
    ) r
  );
end;
$$;

revoke all on function public.hf_sync_require_access(), public.hf_sync_push(uuid, jsonb),
  public.hf_sync_pull(uuid, bigint, integer) from public, anon, authenticated;
grant execute on function public.hf_sync_push(uuid, jsonb), public.hf_sync_pull(uuid, bigint, integer)
  to service_role;
