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
    status         text not null check (status in ('approved', 'needs_review')),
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
    for each row execute function belegerfassung.count_daily_total();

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
    with removed as (
        delete from belegerfassung.documents where created_at < now() - interval '7 days' returning 1
    )
    select count(*)::int from removed;
$$;
