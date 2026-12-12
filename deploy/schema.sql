set client_min_messages = warning;
create schema if not exists belegerfassung;

create table if not exists belegerfassung.documents (
    id             uuid primary key default gen_random_uuid(),
    session_id     text not null,
    source         text not null,
    channel        text not null,
    document_type  text not null,
    vendor_key     text not null default 'unknown',
    vendor         text,
    invoice_number text,
    invoice_date   date,
    total_net      numeric(12, 2),
    tax_rate       numeric(5, 2),
    total_tax      numeric(12, 2),
    total_gross    numeric(12, 2),
    status         text not null,
    review_reasons text[] not null default '{}',
    summary        text,
    notes          text[] not null default '{}',
    models         text[] not null,
    escalated      boolean not null,
    input_tokens   integer not null check (input_tokens >= 0),
    output_tokens  integer not null check (output_tokens >= 0),
    cost_usd       numeric(10, 6) not null check (cost_usd >= 0),
    latency_ms     integer not null check (latency_ms >= 0),
    created_at     timestamptz not null default now()
);

alter table belegerfassung.documents add column if not exists stack_id uuid;
alter table belegerfassung.documents add column if not exists first_page integer;
alter table belegerfassung.documents add column if not exists last_page integer;
alter table belegerfassung.documents drop constraint if exists documents_status_check;
alter table belegerfassung.documents add constraint documents_status_check
    check (status in ('approved', 'filed', 'needs_review'));

create table if not exists belegerfassung.customers (
    key    text primary key,
    name   text not null,
    street text not null,
    city   text not null,
    vat_id text
);

create table if not exists belegerfassung.stacks (
    id            uuid primary key default gen_random_uuid(),
    session_id    text not null,
    source        text not null,
    pages         integer not null check (pages > 0),
    documents     integer not null check (documents >= 0),
    models        text[] not null,
    escalated     boolean not null,
    input_tokens  integer not null check (input_tokens >= 0),
    output_tokens integer not null check (output_tokens >= 0),
    cost_usd      numeric(10, 6) not null check (cost_usd >= 0),
    latency_ms    integer not null check (latency_ms >= 0),
    created_at    timestamptz not null default now()
);

create index if not exists stacks_created_at on belegerfassung.stacks (created_at);
create index if not exists documents_session on belegerfassung.documents (session_id);

create table if not exists belegerfassung.sample_answers (
    sample     text primary key,
    stack_id   uuid not null,
    answer     jsonb not null,
    created_at timestamptz not null default now()
);

create unique index if not exists documents_one_booking_per_session
    on belegerfassung.documents (session_id, vendor_key, upper(regexp_replace(invoice_number, '\s', '', 'g')))
    where status = 'approved';

create index if not exists documents_created_at on belegerfassung.documents (created_at);

create table if not exists belegerfassung.daily_totals (
    day          date primary key,
    documents    integer not null default 0,
    approved     integer not null default 0,
    needs_review integer not null default 0,
    escalated    integer not null default 0,
    cost_usd     numeric(12, 6) not null default 0
);

create or replace function belegerfassung.route_duplicate_invoice()
returns trigger
language plpgsql
as $$
begin
    if new.status = 'approved' and exists (
        select 1
        from belegerfassung.documents booked
        where booked.status = 'approved'
          and booked.session_id = new.session_id
          and booked.vendor_key = new.vendor_key
          and upper(regexp_replace(booked.invoice_number, '\s', '', 'g'))
            = upper(regexp_replace(new.invoice_number, '\s', '', 'g'))
    ) then
        new.status := 'needs_review';
        new.review_reasons := array_append(new.review_reasons, 'invoice already booked');
    end if;
    return new;
end;
$$;

create or replace trigger documents_route_duplicate
    before insert on belegerfassung.documents
    for each row execute function belegerfassung.route_duplicate_invoice();

create or replace function belegerfassung.count_daily_total()
returns trigger
language plpgsql
as $$
begin
    insert into belegerfassung.daily_totals as totals (day, documents, approved, needs_review, escalated, cost_usd)
    values (
        (new.created_at at time zone 'Europe/Berlin')::date,
        1,
        (new.status = 'approved')::int,
        (new.status = 'needs_review')::int,
        new.escalated::int,
        new.cost_usd
    )
    on conflict (day) do update set
        documents = totals.documents + 1,
        approved = totals.approved + excluded.approved,
        needs_review = totals.needs_review + excluded.needs_review,
        escalated = totals.escalated + excluded.escalated,
        cost_usd = totals.cost_usd + excluded.cost_usd;
    return new;
end;
$$;

create or replace trigger documents_count_daily_total
    after insert on belegerfassung.documents
    for each row when (new.stack_id is null or new.cost_usd > 0)
    execute function belegerfassung.count_daily_total();

create or replace function belegerfassung.store_document(doc jsonb)
returns setof belegerfassung.documents
language sql
as $$
    insert into belegerfassung.documents (
        session_id, source, channel, document_type, vendor_key, vendor, invoice_number,
        invoice_date, total_net, tax_rate, total_tax, total_gross, status, review_reasons,
        summary, notes, models, escalated, input_tokens, output_tokens, cost_usd, latency_ms
    )
    select
        doc->>'session_id', doc->>'source', doc->>'channel', doc->>'document_type',
        coalesce(doc->>'vendor_key', 'unknown'), doc->>'vendor', doc->>'invoice_number',
        (doc->>'invoice_date')::date, (doc->>'total_net')::numeric, (doc->>'tax_rate')::numeric,
        (doc->>'total_tax')::numeric, (doc->>'total_gross')::numeric, doc->>'status',
        array(select jsonb_array_elements_text(coalesce(doc->'review_reasons', '[]'))),
        doc->>'summary',
        array(select jsonb_array_elements_text(coalesce(doc->'notes', '[]'))),
        array(select jsonb_array_elements_text(doc->'models')),
        (doc->>'escalated')::boolean, (doc->>'input_tokens')::int, (doc->>'output_tokens')::int,
        (doc->>'cost_usd')::numeric, (doc->>'latency_ms')::int
    returning *;
$$;

create or replace function belegerfassung.documents_today()
returns integer
language sql
stable
as $$
    select coalesce(
        (select documents from belegerfassung.daily_totals
         where day = (now() at time zone 'Europe/Berlin')::date),
        0
    );
$$;

create or replace function belegerfassung.figures()
returns jsonb
language sql
stable
as $$
    select jsonb_build_object(
        'documents', coalesce(sum(documents), 0),
        'approved', coalesce(sum(approved), 0),
        'needs_review', coalesce(sum(needs_review), 0),
        'escalated', coalesce(sum(escalated), 0),
        'average_cost_usd', case when sum(documents) > 0
            then round(sum(cost_usd) / sum(documents), 6) else null end,
        'since', min(day)
    )
    from belegerfassung.daily_totals;
$$;

create or replace function belegerfassung.purge_old_documents()
returns integer
language sql
as $$
    with kept_stacks as (
        select stack_id from belegerfassung.sample_answers
    ),
    removed as (
        delete from belegerfassung.documents
        where created_at < now() - interval '7 days'
          and (stack_id is null or stack_id not in (select stack_id from kept_stacks)
               or session_id <> (select session_id from belegerfassung.stacks s where s.id = stack_id))
        returning 1
    ),
    removed_stacks as (
        delete from belegerfassung.stacks
        where created_at < now() - interval '7 days'
          and id not in (select stack_id from kept_stacks)
        returning 1
    )
    select (select count(*) from removed)::int + (select count(*) from removed_stacks)::int;
$$;

create or replace function belegerfassung.store_stack(stack jsonb)
returns jsonb
language plpgsql
as $$
declare
    new_stack belegerfassung.stacks;
    stored    jsonb;
begin
    insert into belegerfassung.stacks (
        session_id, source, pages, documents, models, escalated,
        input_tokens, output_tokens, cost_usd, latency_ms
    )
    select
        stack->>'session_id', stack->>'source', (stack->>'pages')::int,
        jsonb_array_length(stack->'documents'),
        array(select jsonb_array_elements_text(stack->'models')),
        (stack->>'escalated')::boolean, (stack->>'input_tokens')::int,
        (stack->>'output_tokens')::int, (stack->>'cost_usd')::numeric, (stack->>'latency_ms')::int
    returning * into new_stack;

    with rows as (
        select row_document, ordinality
        from jsonb_array_elements(stack->'documents') with ordinality as entries(row_document, ordinality)
    ),
    inserted as (
        insert into belegerfassung.documents (
            session_id, source, channel, document_type, vendor_key, vendor, invoice_number,
            invoice_date, total_net, tax_rate, total_tax, total_gross, status, review_reasons,
            summary, notes, models, escalated, input_tokens, output_tokens, cost_usd, latency_ms,
            stack_id, first_page, last_page
        )
        select
            new_stack.session_id, new_stack.source, row_document->>'channel',
            row_document->>'document_type', coalesce(row_document->>'vendor_key', 'unknown'),
            row_document->>'vendor', row_document->>'invoice_number',
            (row_document->>'invoice_date')::date, (row_document->>'total_net')::numeric,
            (row_document->>'tax_rate')::numeric, (row_document->>'total_tax')::numeric,
            (row_document->>'total_gross')::numeric, row_document->>'status',
            array(select jsonb_array_elements_text(coalesce(row_document->'review_reasons', '[]'))),
            row_document->>'summary',
            array(select jsonb_array_elements_text(coalesce(row_document->'notes', '[]'))),
            new_stack.models, new_stack.escalated, 0, 0,
            round(new_stack.cost_usd / greatest(new_stack.documents, 1), 6), 0,
            new_stack.id, (row_document->>'first_page')::int, (row_document->>'last_page')::int
        from rows
        order by ordinality
        returning *
    )
    select coalesce(jsonb_agg(jsonb_build_object(
        'first_page', first_page, 'last_page', last_page, 'status', status,
        'review_reasons', to_jsonb(review_reasons)
    ) order by first_page), '[]'::jsonb)
    into stored
    from inserted;

    return jsonb_build_object('stack_id', new_stack.id, 'documents', stored);
end;
$$;

create or replace function belegerfassung.remember_sample(sample_name text, stack uuid, answer jsonb)
returns void
language sql
as $$
    insert into belegerfassung.sample_answers (sample, stack_id, answer)
    values (sample_name, stack, answer)
    on conflict (sample) do nothing;
$$;

create or replace function belegerfassung.sample_for_session(sample_name text, session text)
returns jsonb
language plpgsql
as $$
declare
    remembered belegerfassung.sample_answers;
begin
    select * into remembered from belegerfassung.sample_answers where sample = sample_name;
    if not found then
        return null;
    end if;
    if not exists (
        select 1 from belegerfassung.documents
        where session_id = session and source = 'sample:' || sample_name
    ) then
        insert into belegerfassung.documents (
            session_id, source, channel, document_type, vendor_key, vendor, invoice_number,
            invoice_date, total_net, tax_rate, total_tax, total_gross, status, review_reasons,
            summary, notes, models, escalated, input_tokens, output_tokens, cost_usd, latency_ms,
            stack_id, first_page, last_page
        )
        select
            session, source, channel, document_type, vendor_key, vendor, invoice_number,
            invoice_date, total_net, tax_rate, total_tax, total_gross, status, review_reasons,
            summary, notes, models, escalated, 0, 0, 0, 0, stack_id, first_page, last_page
        from belegerfassung.documents
        where stack_id = remembered.stack_id and session_id <> session
          and session_id = (select session_id from belegerfassung.stacks where id = remembered.stack_id)
        order by first_page;
    end if;
    return remembered.answer || jsonb_build_object('from_memory', true);
end;
$$;

create or replace function belegerfassung.pages_today()
returns integer
language sql
stable
as $$
    select coalesce(sum(pages), 0)::int
    from belegerfassung.stacks
    where (created_at at time zone 'Europe/Berlin')::date = (now() at time zone 'Europe/Berlin')::date;
$$;

create or replace function belegerfassung.customers_for_session(session text)
returns jsonb
language sql
stable
as $$
    select coalesce(jsonb_agg(customer order by (customer->>'documents_count')::int desc, customer->>'name'), '[]'::jsonb)
    from (
        select jsonb_build_object(
            'key', c.key, 'name', c.name, 'street', c.street, 'city', c.city, 'vat_id', c.vat_id,
            'documents_count', count(d.id),
            'documents', coalesce(jsonb_agg(jsonb_build_object(
                'document_type', d.document_type, 'invoice_number', d.invoice_number,
                'invoice_date', d.invoice_date, 'total_gross', d.total_gross, 'status', d.status,
                'review_reasons', to_jsonb(d.review_reasons), 'summary', d.summary,
                'from_stack', d.stack_id is not null, 'first_page', d.first_page,
                'last_page', d.last_page, 'created_at', d.created_at
            ) order by d.created_at desc, d.first_page) filter (where d.id is not null), '[]'::jsonb)
        ) as customer
        from belegerfassung.customers c
        left join belegerfassung.documents d
          on d.vendor_key = c.key and d.session_id = session
        group by c.key, c.name, c.street, c.city, c.vat_id
    ) customers;
$$;
