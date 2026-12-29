
SET check_function_bodies = false;

CREATE SCHEMA telemetry;

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;

CREATE FUNCTION public.clientdb_change_log_attach() RETURNS integer
    LANGUAGE plpgsql
    AS $$
DECLARE
    covered  TEXT[] := ARRAY[
        'people', 'person_aliases', 'matters', 'matter_parties', 'matter_references',
        'matter_children', 'matter_bank_details', 'matter_permissions',
        'matter_folder_locations', 'matter_incidents', 'matter_chronology_events',
        'matter_hearings', 'matter_hearing_events', 'matter_hearing_leads',
        'client_todos', 'attention_items'
    ];
    excluded TEXT[] := ARRAY[
        'matter_live_status'
    ];
    t        TEXT;
    attached INTEGER := 0;
BEGIN
    FOR t IN
        SELECT DISTINCT name FROM (
            SELECT unnest(covered) AS name
            UNION
            SELECT c.relname::text
            FROM pg_class c
            WHERE c.relnamespace = current_schema()::regnamespace
              AND c.relkind IN ('r', 'p')
              AND starts_with(c.relname::text, 'matter_')
        ) names
        WHERE NOT (name = ANY (excluded))
        ORDER BY name
    LOOP
        IF clientdb_change_log_attach_table(t) THEN
            attached := attached + 1;
        END IF;
    END LOOP;
    RETURN attached;
END;
$$;

CREATE FUNCTION public.clientdb_change_log_attach_table(tbl text) RETURNS boolean
    LANGUAGE plpgsql
    AS $$
DECLARE
    rel      REGCLASS := to_regclass(quote_ident(tbl));
    pk_args  TEXT;
BEGIN
    IF rel IS NULL OR tbl = 'clientdb_change_log' THEN
        RETURN false;
    END IF;
    SELECT string_agg(quote_literal(a.attname), ', ' ORDER BY k.ord) INTO pk_args
    FROM pg_index i
    CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
    JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
    WHERE i.indrelid = rel AND i.indisprimary;

    EXECUTE 'DROP TRIGGER IF EXISTS clientdb_change_log ON ' || rel::text;
    EXECUTE 'CREATE TRIGGER clientdb_change_log AFTER INSERT OR UPDATE OR DELETE ON '
        || rel::text || ' FOR EACH ROW EXECUTE FUNCTION clientdb_change_log_capture('
        || COALESCE(pk_args, '') || ')';
    EXECUTE 'DROP TRIGGER IF EXISTS clientdb_change_log_no_truncate ON ' || rel::text;
    EXECUTE 'CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON '
        || rel::text || ' FOR EACH STATEMENT EXECUTE FUNCTION clientdb_change_log_refuse()';
    RETURN true;
END;
$$;

CREATE FUNCTION public.clientdb_change_log_capture() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    old_j   JSONB := NULL;
    new_j   JSONB := NULL;
    key_src JSONB;
    changed TEXT[] := NULL;
    pk_j    JSONB := NULL;
    n       INTEGER;
    who     TEXT;
BEGIN
    IF TG_OP = 'INSERT' THEN
        new_j := to_jsonb(NEW);
        key_src := new_j;
    ELSIF TG_OP = 'DELETE' THEN
        old_j := to_jsonb(OLD);
        key_src := old_j;
    ELSE
        old_j := to_jsonb(OLD);
        new_j := to_jsonb(NEW);
        IF old_j = new_j THEN
            RETURN NULL;
        END IF;
        SELECT array_agg(c.key ORDER BY c.key) INTO changed
        FROM jsonb_each(new_j) AS c
        WHERE c.value IS DISTINCT FROM (old_j -> c.key);
        key_src := old_j;
    END IF;

    IF TG_NARGS > 0 THEN
        pk_j := '{}'::jsonb;
        FOR n IN 0 .. TG_NARGS - 1 LOOP
            pk_j := pk_j || jsonb_build_object(TG_ARGV[0 + n], key_src -> TG_ARGV[0 + n]);
        END LOOP;
    END IF;

    who := NULLIF(current_setting('caseforge.actor', true), '');
    IF who IS NULL THEN
        who := 'db:' || session_user;
    END IF;

    INSERT INTO clientdb_change_log (table_name, op, pk, old_row, new_row, changed_columns, actor, app, txid)
    VALUES (TG_TABLE_NAME, TG_OP, pk_j, old_j, new_j, changed, who,
            NULLIF(current_setting('application_name', true), ''), txid_current());
    RETURN NULL;
END;
$$;

CREATE FUNCTION public.clientdb_change_log_refuse() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_TABLE_NAME = 'clientdb_change_log' THEN
        RAISE EXCEPTION 'clientdb_change_log is append-only';
    END IF;
    RAISE EXCEPTION 'TRUNCATE is refused on a change-logged table; DELETE the rows so each is logged';
END;
$$;

CREATE FUNCTION public.caseforge_ensure_company_reference(p_matter_id integer) RETURNS text
    LANGUAGE plpgsql
    AS $$
DECLARE
    existing TEXT;
    ref_date DATE;
    new_ref TEXT;
    now_ts TEXT := to_char(now() AT TIME ZONE 'utc', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
BEGIN
    SELECT NULLIF(company_reference, ''),
           COALESCE(NULLIF(referral_sent_at, ''), NULLIF(source_email_sent_at, ''), LEFT(created_utc, 10))::DATE
    INTO existing, ref_date
    FROM matters WHERE matter_id = p_matter_id;

    IF existing IS NOT NULL THEN
        RETURN existing;
    END IF;
    IF NOT FOUND OR ref_date IS NULL THEN
        RAISE EXCEPTION USING MESSAGE =
            'matter ' || p_matter_id::TEXT || ' has no referral/created date to generate a reference from';
    END IF;

    new_ref := caseforge_next_company_reference(ref_date);
    UPDATE matters SET company_reference = new_ref WHERE matter_id = p_matter_id;
    UPDATE matter_references SET is_primary = 0, updated_utc = now_ts
        WHERE matter_id = p_matter_id AND ref_type = 'company_ref';

    IF EXISTS (
        SELECT 1 FROM matter_references
        WHERE matter_id = p_matter_id AND ref_type = 'company_ref' AND ref_value_normalised = upper(new_ref)
    ) THEN
        UPDATE matter_references
        SET ref_value = new_ref, source = 'notice_of_acting',
            notes = 'Generated by caseforge_ensure_company_reference()', is_primary = 1, updated_utc = now_ts
        WHERE matter_id = p_matter_id AND ref_type = 'company_ref' AND ref_value_normalised = upper(new_ref);
    ELSE
        INSERT INTO matter_references (
            matter_id, ref_type, ref_value, ref_value_normalised, source, notes,
            is_primary, created_utc, updated_utc
        ) VALUES (
            p_matter_id, 'company_ref', new_ref, upper(new_ref), 'notice_of_acting',
            'Generated by caseforge_ensure_company_reference()', 1, now_ts, now_ts
        );
    END IF;

    RETURN new_ref;
END;
$$;

CREATE FUNCTION public.caseforge_next_company_reference(ref_date date) RETURNS text
    LANGUAGE plpgsql
    AS $_$
DECLARE
    prefix TEXT := to_char(ref_date, 'YYMMDD');
    max_seq INTEGER;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('caseforge_company_reference:' || prefix));

    SELECT COALESCE(MAX(seq), 0) INTO max_seq
    FROM (
        SELECT (regexp_match(company_reference, '^' || prefix || '/(\d{2})FL$'))[1]::INTEGER AS seq
        FROM matters
        WHERE company_reference ILIKE prefix || '/%FL'
        UNION ALL
        SELECT (regexp_match(ref_value, '^' || prefix || '/(\d{2})FL$'))[1]::INTEGER AS seq
        FROM matter_references
        WHERE ref_type = 'company_ref' AND ref_value ILIKE prefix || '/%FL'
    ) seqs;

    RETURN prefix || '/' || lpad((max_seq + 1)::TEXT, 2, '0') || 'FL';
END;
$_$;

SET default_tablespace = '';

SET default_table_access_method = heap;

CREATE TABLE public._migrations (
    migration_id text NOT NULL,
    applied_at timestamp without time zone DEFAULT (now() AT TIME ZONE 'utc'::text) NOT NULL,
    applied_by text
);

CREATE TABLE public.agent_output_feedback_events (
    id integer NOT NULL,
    recorded_at_utc timestamp without time zone NOT NULL,
    source_system text NOT NULL,
    batch_key text NOT NULL,
    client_name text NOT NULL,
    matter_ref text,
    output_path text,
    issue_url text,
    verdict text NOT NULL,
    scope_name text NOT NULL,
    reason_tag text NOT NULL,
    severity text NOT NULL,
    feedback_comment text NOT NULL,
    created_by text NOT NULL
);

ALTER TABLE public.agent_output_feedback_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.agent_output_feedback_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.ai_killswitches (
    flag_name text NOT NULL,
    flag_value text NOT NULL,
    updated_by text NOT NULL,
    updated_utc timestamp without time zone NOT NULL
);

CREATE TABLE public.attention_items (
    item_id text NOT NULL,
    kind text NOT NULL,
    matter_id text DEFAULT ''::text NOT NULL,
    who text DEFAULT ''::text NOT NULL,
    subject text DEFAULT ''::text NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    deadline text DEFAULT ''::text NOT NULL,
    importance text DEFAULT 'normal'::text NOT NULL,
    label text DEFAULT ''::text NOT NULL,
    complaint_domain text DEFAULT ''::text NOT NULL,
    settlement_stage text DEFAULT ''::text NOT NULL,
    sender_domain text DEFAULT ''::text NOT NULL,
    web_link text DEFAULT ''::text NOT NULL,
    message_key text NOT NULL,
    created_utc text NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    done_by text DEFAULT ''::text NOT NULL,
    done_utc text,
    complaint_topic text DEFAULT ''::text NOT NULL,
    counsel_names text DEFAULT ''::text NOT NULL,
    chambers_name text DEFAULT ''::text NOT NULL,
    conversation_id text DEFAULT ''::text NOT NULL,
    received_utc text DEFAULT ''::text NOT NULL,
    done_reason text DEFAULT ''::text NOT NULL,
    reply_sent_utc text DEFAULT ''::text NOT NULL,
    severity text DEFAULT ''::text NOT NULL
);

CREATE TABLE public.billing_actions (
    record_id text NOT NULL,
    matter_id integer,
    client_name text,
    case_ref text,
    matter_type text,
    action_date text,
    source_type text,
    source_file text,
    source_locator text,
    source_timestamp text,
    direction text,
    party text,
    action_type text,
    description text,
    minutes integer,
    units text,
    unit_basis text,
    rate_regime text,
    rate_code text,
    rate_source_id text,
    unit_rate_gbp text,
    net_amount_gbp text,
    vat_rate text,
    vat_amount_gbp text,
    gross_amount_gbp text,
    evidence_status text,
    maths_status text,
    row_status text,
    reviewer text,
    reviewed_on text,
    trust_notes text,
    created_utc text NOT NULL,
    updated_utc text NOT NULL
);

CREATE TABLE public.billing_rate_sources (
    source_id text NOT NULL,
    source_type text,
    title text,
    location text,
    status text,
    verified_on text,
    scope text,
    notes text,
    created_utc text NOT NULL,
    updated_utc text NOT NULL
);

CREATE TABLE public.bug_feature_reports (
    report_id text NOT NULL,
    kind text NOT NULL,
    note text NOT NULL,
    reporter text NOT NULL,
    page text DEFAULT ''::text NOT NULL,
    build text DEFAULT ''::text NOT NULL,
    created_utc text NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    done_by text DEFAULT ''::text NOT NULL,
    done_utc text DEFAULT ''::text NOT NULL
);

CREATE TABLE public.client_search_events (
    event_id text NOT NULL,
    recorded_at text NOT NULL,
    query_kind text,
    resolver_success boolean NOT NULL,
    confidence_hint text,
    is_typo boolean NOT NULL,
    runtime_label text,
    inserted_utc timestamp without time zone NOT NULL
);

CREATE TABLE public.client_todos (
    todo_id text NOT NULL,
    title text NOT NULL,
    notes text DEFAULT ''::text NOT NULL,
    matter_id integer,
    assignee text DEFAULT ''::text NOT NULL,
    created_by text DEFAULT ''::text NOT NULL,
    due_utc text,
    due_has_time integer DEFAULT 0 NOT NULL,
    starred integer DEFAULT 0 NOT NULL,
    my_day_date text,
    source text DEFAULT 'manual'::text NOT NULL,
    source_ref text DEFAULT ''::text NOT NULL,
    created_utc text NOT NULL,
    updated_utc text NOT NULL,
    done_utc text,
    done_by text DEFAULT ''::text NOT NULL,
    deleted_utc text,
    draft_link text DEFAULT ''::text NOT NULL,
    owner text DEFAULT ''::text NOT NULL,
    migrated_from text DEFAULT ''::text NOT NULL
);

CREATE TABLE public.clientdb_change_log (
    id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    table_name text NOT NULL,
    op text NOT NULL,
    pk jsonb,
    old_row jsonb,
    new_row jsonb,
    changed_columns text[],
    actor text,
    app text,
    txid bigint NOT NULL,
    CONSTRAINT clientdb_change_log_op_check CHECK ((op = ANY (ARRAY['INSERT'::text, 'UPDATE'::text, 'DELETE'::text])))
);

CREATE SEQUENCE public.clientdb_change_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.clientdb_change_log_id_seq OWNED BY public.clientdb_change_log.id;

CREATE TABLE public.clientdb_normalise_log (
    log_id bigint NOT NULL,
    run_tag text NOT NULL,
    table_name text NOT NULL,
    pk_column text NOT NULL,
    pk_value text NOT NULL,
    column_name text NOT NULL,
    old_value text,
    new_value text,
    applied_utc timestamp with time zone DEFAULT (now() AT TIME ZONE 'utc'::text) NOT NULL,
    reverted_utc timestamp with time zone
);

CREATE SEQUENCE public.clientdb_normalise_log_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.clientdb_normalise_log_log_id_seq OWNED BY public.clientdb_normalise_log.log_id;

CREATE TABLE public.common_document_titles (
    title_id text NOT NULL,
    title text NOT NULL,
    added_by text DEFAULT ''::text NOT NULL,
    added_utc text NOT NULL,
    removed_by text DEFAULT ''::text NOT NULL,
    removed_utc text
);

CREATE TABLE public.graph_api_calls_daily (
    day_utc text NOT NULL,
    call_type text NOT NULL,
    total_calls integer NOT NULL,
    success_count integer NOT NULL,
    error_count integer NOT NULL,
    avg_duration_ms integer,
    runtime_label text,
    inserted_utc timestamp without time zone NOT NULL
);

CREATE TABLE public.import_runs (
    import_run_id integer NOT NULL,
    started_utc text NOT NULL,
    completed_utc text NOT NULL,
    people_count integer NOT NULL,
    matter_count integer NOT NULL,
    alias_count integer NOT NULL,
    reference_count integer NOT NULL,
    party_count integer NOT NULL,
    missing_report_path text
);

ALTER TABLE public.import_runs ALTER COLUMN import_run_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.import_runs_import_run_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.instance_control (
    job_name text NOT NULL,
    active_hostname text NOT NULL,
    updated_by text NOT NULL,
    updated_utc timestamp without time zone NOT NULL,
    ack_hostname text,
    ack_utc timestamp without time zone
);

CREATE TABLE public.instance_handoff_notes (
    id integer NOT NULL,
    created_utc timestamp without time zone NOT NULL,
    source_host text NOT NULL,
    title text NOT NULL,
    body text NOT NULL,
    acknowledged_by text,
    acknowledged_utc timestamp without time zone
);

ALTER TABLE public.instance_handoff_notes ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.instance_handoff_notes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.locked_folders (
    folder_path text NOT NULL,
    locked_by text NOT NULL,
    locked_utc text NOT NULL,
    reason text DEFAULT ''::text NOT NULL
);

CREATE TABLE public.matter_bank_details (
    bank_detail_id integer NOT NULL,
    matter_id integer NOT NULL,
    account_name text,
    account_number text,
    sort_code text,
    amount text,
    notes text,
    source text,
    created_utc timestamp without time zone,
    updated_utc timestamp without time zone
);

ALTER TABLE public.matter_bank_details ALTER COLUMN bank_detail_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.matter_bank_details_bank_detail_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.matter_billing_items (
    item_id text NOT NULL,
    matter_id text NOT NULL,
    item_date text NOT NULL,
    category text NOT NULL,
    description text NOT NULL,
    quantity text DEFAULT '1'::text NOT NULL,
    minutes integer DEFAULT 0 NOT NULL,
    rate text NOT NULL,
    net_amount text NOT NULL,
    vat_amount text NOT NULL,
    work_id text,
    case_ref text,
    source_file text,
    client_name text,
    created_at text NOT NULL,
    party text,
    document_url text,
    linked_item_id text,
    schedule integer,
    tbc_category text,
    removed_utc text,
    removed_by text,
    restored_utc text,
    restored_by text
);

CREATE TABLE public.matter_children (
    child_id integer NOT NULL,
    matter_id integer NOT NULL,
    child_name text,
    dob_iso text,
    gender text,
    parental_responsibility text,
    notes text,
    source text,
    created_utc timestamp without time zone,
    updated_utc timestamp without time zone,
    name_first text,
    name_middle text,
    name_last text,
    lives_with text,
    client_person_id integer,
    respondent_party_id integer,
    other_names text
);

ALTER TABLE public.matter_children ALTER COLUMN child_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.matter_children_child_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.matter_chronology_events (
    event_id integer NOT NULL,
    matter_id integer NOT NULL,
    event_date text,
    event_time text,
    event_type text,
    hearing_type text,
    on_notice boolean,
    event_text text,
    outcome text,
    source_label text,
    source_path_or_item_id text,
    court_facing boolean,
    include_in_bundle boolean,
    confidence text,
    created_utc text,
    updated_utc text
);

CREATE SEQUENCE public.matter_chronology_events_event_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.matter_chronology_events_event_id_seq OWNED BY public.matter_chronology_events.event_id;

CREATE TABLE public.matter_folder_locations (
    matter_id integer NOT NULL,
    client_name text,
    matter_name text,
    storage_root text,
    site_id text,
    drive_id text,
    matter_folder_id text,
    matter_folder_path text,
    matter_folder_name text,
    attendance_folder_id text,
    attendance_folder_name text,
    source text,
    last_verified_utc timestamp without time zone NOT NULL,
    created_at timestamp without time zone NOT NULL,
    updated_at timestamp without time zone NOT NULL
);

CREATE TABLE public.matter_hearing_events (
    event_id integer NOT NULL,
    hearing_id integer NOT NULL,
    at_utc text NOT NULL,
    actor text NOT NULL,
    action text NOT NULL,
    before_json text DEFAULT ''::text NOT NULL,
    after_json text DEFAULT ''::text NOT NULL,
    source_message_id text DEFAULT ''::text NOT NULL
);

CREATE SEQUENCE public.matter_hearing_events_event_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.matter_hearing_events_event_id_seq OWNED BY public.matter_hearing_events.event_id;

CREATE TABLE public.matter_hearing_leads (
    lead_id integer NOT NULL,
    source_message_id text NOT NULL,
    source_subject text DEFAULT ''::text NOT NULL,
    source_received_utc text DEFAULT ''::text NOT NULL,
    source_web_link text DEFAULT ''::text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    state text DEFAULT 'open'::text NOT NULL,
    created_utc text NOT NULL,
    updated_utc text NOT NULL,
    updated_by text DEFAULT ''::text NOT NULL
);

CREATE SEQUENCE public.matter_hearing_leads_lead_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.matter_hearing_leads_lead_id_seq OWNED BY public.matter_hearing_leads.lead_id;

CREATE TABLE public.matter_hearings (
    hearing_id integer NOT NULL,
    hearing_uid text NOT NULL,
    matter_id integer,
    case_ref text DEFAULT ''::text NOT NULL,
    hearing_date text NOT NULL,
    hearing_time text,
    duration_minutes integer DEFAULT 60 NOT NULL,
    hearing_type text DEFAULT ''::text NOT NULL,
    order_types text DEFAULT ''::text NOT NULL,
    is_final integer DEFAULT 0 NOT NULL,
    court text DEFAULT ''::text NOT NULL,
    mode text DEFAULT ''::text NOT NULL,
    join_url text DEFAULT ''::text NOT NULL,
    applicant text DEFAULT ''::text NOT NULL,
    respondent text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'scheduled'::text NOT NULL,
    review_state text DEFAULT 'ok'::text NOT NULL,
    review_reason text DEFAULT ''::text NOT NULL,
    confidence real,
    source_kind text DEFAULT 'manual'::text NOT NULL,
    source_message_id text DEFAULT ''::text NOT NULL,
    source_subject text DEFAULT ''::text NOT NULL,
    source_received_utc text DEFAULT ''::text NOT NULL,
    source_web_link text DEFAULT ''::text NOT NULL,
    notes text DEFAULT ''::text NOT NULL,
    human_edited integer DEFAULT 0 NOT NULL,
    created_utc text NOT NULL,
    updated_utc text NOT NULL,
    updated_by text DEFAULT ''::text NOT NULL,
    counsel text DEFAULT ''::text NOT NULL,
    chambers text DEFAULT ''::text NOT NULL,
    duration_stated integer DEFAULT 1 NOT NULL,
    vacate_kind text DEFAULT ''::text NOT NULL,
    replaced_by_hearing_id integer,
    request_state text DEFAULT ''::text NOT NULL,
    request_reason text DEFAULT ''::text NOT NULL,
    hearing_end_date text DEFAULT ''::text NOT NULL,
    hearing_dates text DEFAULT ''::text NOT NULL,
    notice text DEFAULT ''::text NOT NULL,
    not_before_date text DEFAULT ''::text NOT NULL
);

CREATE SEQUENCE public.matter_hearings_hearing_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.matter_hearings_hearing_id_seq OWNED BY public.matter_hearings.hearing_id;

CREATE TABLE public.matter_incidents (
    incident_id integer NOT NULL,
    matter_id integer NOT NULL,
    incident_date text,
    incident_type text,
    summary text,
    police_called boolean,
    crime_reference text,
    arrest_status text,
    bail_status text,
    source_label text,
    source_date text,
    confidence text,
    created_utc text,
    updated_utc text
);

CREATE SEQUENCE public.matter_incidents_incident_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.matter_incidents_incident_id_seq OWNED BY public.matter_incidents.incident_id;

CREATE TABLE public.matter_live_status (
    matter_id integer NOT NULL,
    latest_live_status text,
    order_status text,
    sealed_order_status text,
    service_status text,
    next_hearing_text text,
    awaiting_next_step text,
    last_client_chase text,
    last_material_email_received text,
    last_material_email_subject text,
    status_changed_at text,
    created_utc text NOT NULL,
    updated_utc text NOT NULL,
    draft_order_status text,
    waiting_for_sealed_order boolean NOT NULL
);

CREATE TABLE public.matter_milestones (
    matter_id text NOT NULL,
    milestone text NOT NULL,
    at_utc text DEFAULT ''::text NOT NULL,
    source text DEFAULT ''::text NOT NULL,
    set_by text DEFAULT ''::text NOT NULL,
    recorded_utc text NOT NULL,
    link text DEFAULT ''::text NOT NULL
);

CREATE TABLE public.matter_order_types (
    matter_order_type_id integer NOT NULL,
    matter_id integer NOT NULL,
    order_type_code text NOT NULL,
    source_text text,
    created_utc text NOT NULL,
    updated_utc text NOT NULL
);

ALTER TABLE public.matter_order_types ALTER COLUMN matter_order_type_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.matter_order_types_matter_order_type_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.matter_parties (
    matter_party_id integer NOT NULL,
    matter_id integer NOT NULL,
    role text NOT NULL,
    display_name text NOT NULL,
    display_name_key text NOT NULL,
    dob_iso text,
    address_text text,
    phone_primary text,
    phone_digits text,
    email_primary text,
    phone_digits_key text NOT NULL,
    email_primary_key text NOT NULL,
    created_utc text NOT NULL,
    updated_utc text NOT NULL,
    name_first text,
    name_middle text,
    name_last text,
    address_line1 text,
    address_line2 text,
    address_line3 text,
    address_line4 text,
    address_postcode text,
    aka_name text,
    address_owner text,
    phone_owner text,
    email_owner text,
    work_address_line1 text DEFAULT ''::text NOT NULL,
    work_address_line2 text DEFAULT ''::text NOT NULL,
    work_address_line3 text DEFAULT ''::text NOT NULL,
    work_address_line4 text DEFAULT ''::text NOT NULL,
    work_address_postcode text DEFAULT ''::text NOT NULL,
    sex text,
    sex_other text,
    other_address_text text
);

ALTER TABLE public.matter_parties ALTER COLUMN matter_party_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.matter_parties_matter_party_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.matter_permissions (
    matter_id integer NOT NULL,
    allow_email_print boolean,
    email_print_set_at timestamp without time zone,
    email_print_set_by text,
    notes text,
    created_at timestamp without time zone NOT NULL,
    updated_at timestamp without time zone NOT NULL,
    allow_casework boolean,
    casework_set_at timestamp without time zone,
    casework_set_by text,
    allow_folder_create boolean,
    folder_create_set_at timestamp without time zone,
    folder_create_set_by text
);

CREATE TABLE public.matter_references (
    reference_id integer NOT NULL,
    matter_id integer NOT NULL,
    ref_type text NOT NULL,
    ref_value text NOT NULL,
    ref_value_normalised text NOT NULL,
    source text NOT NULL,
    notes text,
    is_primary integer NOT NULL,
    created_utc text NOT NULL,
    updated_utc text NOT NULL
);

ALTER TABLE public.matter_references ALTER COLUMN reference_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.matter_references_reference_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.matter_virtual_scans (
    scan_id text NOT NULL,
    matter_id integer NOT NULL,
    document_id text NOT NULL,
    document_title text NOT NULL,
    date_received text NOT NULL,
    pressed_by text DEFAULT ''::text NOT NULL,
    pressed_utc text NOT NULL,
    filed_path text DEFAULT ''::text NOT NULL,
    filed_url text DEFAULT ''::text NOT NULL,
    billing_item_id text DEFAULT ''::text NOT NULL,
    billing_note text DEFAULT ''::text NOT NULL,
    pages integer,
    text_chars integer,
    status text DEFAULT 'filed'::text NOT NULL,
    undone_by text DEFAULT ''::text NOT NULL,
    undone_utc text,
    moved_to text DEFAULT ''::text NOT NULL,
    copies integer DEFAULT 1 NOT NULL
);

CREATE TABLE public.matters (
    matter_id integer NOT NULL,
    matter_key text NOT NULL,
    primary_person_id integer NOT NULL,
    canonical_name text NOT NULL,
    client_role text,
    intake_source text,
    referral_source text,
    referral_sent_at text,
    source_email_sent_at text,
    review_required integer NOT NULL,
    review_reasons text,
    company_reference text,
    has_c8 integer NOT NULL,
    withheld_fields text,
    order_requested_text text,
    benefits_canonical text,
    children_summary text,
    property_summary text,
    live_matter_folder text,
    repo_client_folder text,
    legal_aid_tracker_status text NOT NULL,
    partner_status text NOT NULL,
    tracker_notes text,
    source_csv_row integer,
    source_card_path text,
    source_details_path text,
    created_utc text NOT NULL,
    updated_utc text NOT NULL,
    closed_by text,
    closed_notes text,
    closed_at timestamp without time zone,
    relationship_start text,
    relationship_end text,
    appropriate_adult text,
    ccl_generated_at timestamp with time zone,
    ccl_signed_at timestamp with time zone,
    order_type_tags text,
    c8_phone integer DEFAULT 0 NOT NULL,
    c8_email integer DEFAULT 0 NOT NULL,
    c8_address integer DEFAULT 0 NOT NULL,
    marriage_date text,
    divorce_date text,
    lived_together text,
    married text,
    bail_conditions text,
    bail_end_date text,
    crime_refs text,
    bail_dvpo_restrictions text,
    wages text,
    maintenance text,
    childcare text,
    car text,
    further_info text,
    property text,
    value_mortgage_os text,
    rent_mortgage_pcm text
);

ALTER TABLE public.matters ALTER COLUMN matter_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.matters_matter_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.notification_state (
    user_key text NOT NULL,
    nid text NOT NULL,
    state text NOT NULL,
    set_by text DEFAULT ''::text NOT NULL,
    set_utc text NOT NULL,
    auto integer DEFAULT 0 NOT NULL
);

CREATE TABLE public.people (
    person_id integer NOT NULL,
    canonical_name text NOT NULL,
    canonical_name_key text NOT NULL,
    dob_iso text,
    phone_primary text,
    phone_digits text,
    email_primary text,
    nino_canonical text,
    created_utc text NOT NULL,
    updated_utc text NOT NULL,
    name_first text,
    name_middle text,
    name_last text,
    address_text text,
    address_line1 text,
    address_line2 text,
    address_line3 text,
    address_line4 text,
    address_postcode text,
    sex text,
    sex_other text,
    other_names text,
    other_address_line1 text,
    other_address_line2 text,
    other_address_line3 text,
    other_address_line4 text,
    other_address_postcode text
);

ALTER TABLE public.people ALTER COLUMN person_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.people_person_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.person_aliases (
    alias_id integer NOT NULL,
    person_id integer NOT NULL,
    alias_text text NOT NULL,
    alias_normalised text NOT NULL,
    alias_kind text NOT NULL,
    source text NOT NULL,
    note text,
    added_at text,
    created_utc text NOT NULL,
    updated_utc text NOT NULL
);

ALTER TABLE public.person_aliases ALTER COLUMN alias_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.person_aliases_alias_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.runtime_activation_events (
    event_id text NOT NULL,
    event text NOT NULL,
    run_utc text NOT NULL,
    run_end_utc text,
    runtime_label text,
    model_label text,
    command text,
    sub_results_json text,
    inserted_utc timestamp without time zone NOT NULL
);

CREATE TABLE public.shadow_folder_moves (
    local_id integer NOT NULL,
    client_folder text NOT NULL,
    action_type text NOT NULL,
    source_ref text,
    target_path text NOT NULL,
    duplicate_group_id text,
    status text NOT NULL,
    note text NOT NULL,
    created_utc timestamp without time zone NOT NULL,
    updated_utc timestamp without time zone NOT NULL,
    pushed_utc timestamp without time zone,
    reverted_utc timestamp without time zone
);

CREATE TABLE telemetry.client_search_events (
    event_id text NOT NULL,
    recorded_at text NOT NULL,
    query_kind text,
    resolver_success smallint DEFAULT 0 NOT NULL,
    confidence_hint text,
    is_typo smallint DEFAULT 0 NOT NULL,
    runtime_label text,
    inserted_utc timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE telemetry.graph_api_calls_daily (
    day_utc text NOT NULL,
    call_type text NOT NULL,
    total_calls integer DEFAULT 0 NOT NULL,
    success_count integer DEFAULT 0 NOT NULL,
    error_count integer DEFAULT 0 NOT NULL,
    avg_duration_ms integer,
    runtime_label text,
    inserted_utc timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE telemetry.runtime_activation_events (
    event_id text NOT NULL,
    event text NOT NULL,
    run_utc text NOT NULL,
    run_end_utc text,
    runtime_label text,
    model_label text,
    command text,
    sub_results_json text,
    inserted_utc timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE telemetry.runtime_event_hourly (
    hour_utc text NOT NULL,
    runtime_label text NOT NULL,
    event_name text NOT NULL,
    events integer DEFAULT 0 NOT NULL,
    errors integer DEFAULT 0 NOT NULL,
    first_timestamp text,
    last_timestamp text,
    updated_utc text,
    inserted_utc timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE telemetry.session_events (
    event_key text NOT NULL,
    "timestamp" text NOT NULL,
    model_label text,
    tool_name text NOT NULL,
    target text,
    session_id text,
    inserted_utc text NOT NULL
);

CREATE TABLE telemetry.startup_scorecards_summary (
    scorecard_id text NOT NULL,
    run_utc text NOT NULL,
    run_end_utc text,
    runtime_label text,
    model_label text,
    graph_scan_success smallint DEFAULT 0 NOT NULL,
    emails_considered integer,
    matched integer,
    unmatched integer,
    same_day_count integer,
    high_count integer,
    normal_count integer,
    low_count integer,
    sub_results_json text,
    inserted_utc timestamp with time zone DEFAULT now() NOT NULL
);

ALTER TABLE ONLY public.clientdb_change_log ALTER COLUMN id SET DEFAULT nextval('public.clientdb_change_log_id_seq'::regclass);

ALTER TABLE ONLY public.clientdb_normalise_log ALTER COLUMN log_id SET DEFAULT nextval('public.clientdb_normalise_log_log_id_seq'::regclass);

ALTER TABLE ONLY public.matter_chronology_events ALTER COLUMN event_id SET DEFAULT nextval('public.matter_chronology_events_event_id_seq'::regclass);

ALTER TABLE ONLY public.matter_hearing_events ALTER COLUMN event_id SET DEFAULT nextval('public.matter_hearing_events_event_id_seq'::regclass);

ALTER TABLE ONLY public.matter_hearing_leads ALTER COLUMN lead_id SET DEFAULT nextval('public.matter_hearing_leads_lead_id_seq'::regclass);

ALTER TABLE ONLY public.matter_hearings ALTER COLUMN hearing_id SET DEFAULT nextval('public.matter_hearings_hearing_id_seq'::regclass);

ALTER TABLE ONLY public.matter_incidents ALTER COLUMN incident_id SET DEFAULT nextval('public.matter_incidents_incident_id_seq'::regclass);

ALTER TABLE ONLY public._migrations
    ADD CONSTRAINT _migrations_pkey PRIMARY KEY (migration_id);

ALTER TABLE ONLY public.agent_output_feedback_events
    ADD CONSTRAINT agent_output_feedback_events_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.ai_killswitches
    ADD CONSTRAINT ai_killswitches_pkey PRIMARY KEY (flag_name);

ALTER TABLE ONLY public.attention_items
    ADD CONSTRAINT attention_items_pkey PRIMARY KEY (item_id);

ALTER TABLE ONLY public.billing_actions
    ADD CONSTRAINT billing_actions_pkey PRIMARY KEY (record_id);

ALTER TABLE ONLY public.billing_rate_sources
    ADD CONSTRAINT billing_rate_sources_pkey PRIMARY KEY (source_id);

ALTER TABLE ONLY public.bug_feature_reports
    ADD CONSTRAINT bug_feature_reports_pkey PRIMARY KEY (report_id);

ALTER TABLE ONLY public.client_search_events
    ADD CONSTRAINT client_search_events_pkey PRIMARY KEY (event_id);

ALTER TABLE ONLY public.client_todos
    ADD CONSTRAINT client_todos_pkey PRIMARY KEY (todo_id);

ALTER TABLE ONLY public.clientdb_change_log
    ADD CONSTRAINT clientdb_change_log_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.clientdb_normalise_log
    ADD CONSTRAINT clientdb_normalise_log_pkey PRIMARY KEY (log_id);

ALTER TABLE ONLY public.common_document_titles
    ADD CONSTRAINT common_document_titles_pkey PRIMARY KEY (title_id);

ALTER TABLE ONLY public.graph_api_calls_daily
    ADD CONSTRAINT graph_api_calls_daily_pkey PRIMARY KEY (day_utc, call_type);

ALTER TABLE ONLY public.import_runs
    ADD CONSTRAINT import_runs_pkey PRIMARY KEY (import_run_id);

ALTER TABLE ONLY public.instance_control
    ADD CONSTRAINT instance_control_pkey PRIMARY KEY (job_name);

ALTER TABLE ONLY public.instance_handoff_notes
    ADD CONSTRAINT instance_handoff_notes_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.locked_folders
    ADD CONSTRAINT locked_folders_pkey PRIMARY KEY (folder_path);

ALTER TABLE ONLY public.matter_bank_details
    ADD CONSTRAINT matter_bank_details_pkey PRIMARY KEY (bank_detail_id);

ALTER TABLE ONLY public.matter_billing_items
    ADD CONSTRAINT matter_billing_items_pkey PRIMARY KEY (item_id);

ALTER TABLE ONLY public.matter_children
    ADD CONSTRAINT matter_children_pkey PRIMARY KEY (child_id);

ALTER TABLE ONLY public.matter_chronology_events
    ADD CONSTRAINT matter_chronology_events_pkey PRIMARY KEY (event_id);

ALTER TABLE ONLY public.matter_folder_locations
    ADD CONSTRAINT matter_folder_locations_pkey PRIMARY KEY (matter_id);

ALTER TABLE ONLY public.matter_hearing_events
    ADD CONSTRAINT matter_hearing_events_pkey PRIMARY KEY (event_id);

ALTER TABLE ONLY public.matter_hearing_leads
    ADD CONSTRAINT matter_hearing_leads_pkey PRIMARY KEY (lead_id);

ALTER TABLE ONLY public.matter_hearings
    ADD CONSTRAINT matter_hearings_pkey PRIMARY KEY (hearing_id);

ALTER TABLE ONLY public.matter_incidents
    ADD CONSTRAINT matter_incidents_pkey PRIMARY KEY (incident_id);

ALTER TABLE ONLY public.matter_live_status
    ADD CONSTRAINT matter_live_status_pkey PRIMARY KEY (matter_id);

ALTER TABLE ONLY public.matter_milestones
    ADD CONSTRAINT matter_milestones_pkey PRIMARY KEY (matter_id, milestone);

ALTER TABLE ONLY public.matter_order_types
    ADD CONSTRAINT matter_order_types_pkey PRIMARY KEY (matter_order_type_id);

ALTER TABLE ONLY public.matter_parties
    ADD CONSTRAINT matter_parties_pkey PRIMARY KEY (matter_party_id);

ALTER TABLE ONLY public.matter_permissions
    ADD CONSTRAINT matter_permissions_pkey PRIMARY KEY (matter_id);

ALTER TABLE ONLY public.matter_references
    ADD CONSTRAINT matter_references_pkey PRIMARY KEY (reference_id);

ALTER TABLE ONLY public.matter_virtual_scans
    ADD CONSTRAINT matter_virtual_scans_pkey PRIMARY KEY (scan_id);

ALTER TABLE ONLY public.matters
    ADD CONSTRAINT matters_pkey PRIMARY KEY (matter_id);

ALTER TABLE ONLY public.notification_state
    ADD CONSTRAINT notification_state_pkey PRIMARY KEY (user_key, nid);

ALTER TABLE ONLY public.people
    ADD CONSTRAINT people_pkey PRIMARY KEY (person_id);

ALTER TABLE ONLY public.person_aliases
    ADD CONSTRAINT person_aliases_pkey PRIMARY KEY (alias_id);

ALTER TABLE ONLY public.runtime_activation_events
    ADD CONSTRAINT runtime_activation_events_pkey PRIMARY KEY (event_id);

ALTER TABLE ONLY public.shadow_folder_moves
    ADD CONSTRAINT shadow_folder_moves_pkey PRIMARY KEY (local_id);

ALTER TABLE ONLY telemetry.client_search_events
    ADD CONSTRAINT client_search_events_pkey PRIMARY KEY (event_id);

ALTER TABLE ONLY telemetry.graph_api_calls_daily
    ADD CONSTRAINT graph_api_calls_daily_pkey PRIMARY KEY (day_utc, call_type);

ALTER TABLE ONLY telemetry.runtime_activation_events
    ADD CONSTRAINT runtime_activation_events_pkey PRIMARY KEY (event_id);

ALTER TABLE ONLY telemetry.runtime_event_hourly
    ADD CONSTRAINT runtime_event_hourly_pkey PRIMARY KEY (hour_utc, runtime_label, event_name);

ALTER TABLE ONLY telemetry.session_events
    ADD CONSTRAINT session_events_pkey PRIMARY KEY (event_key);

ALTER TABLE ONLY telemetry.startup_scorecards_summary
    ADD CONSTRAINT startup_scorecards_summary_pkey PRIMARY KEY (scorecard_id);

CREATE INDEX idx_clientdb_normalise_log_run ON public.clientdb_normalise_log USING btree (run_tag);

CREATE INDEX idx_matter_billing_items_matter ON public.matter_billing_items USING btree (matter_id, item_date);

CREATE INDEX ix_attention_items_matter ON public.attention_items USING btree (matter_id);

CREATE INDEX ix_attention_items_open ON public.attention_items USING btree (status, kind, created_utc);

CREATE INDEX ix_bug_feature_reports_created ON public.bug_feature_reports USING btree (created_utc);

CREATE INDEX ix_client_todos_matter ON public.client_todos USING btree (matter_id);

CREATE INDEX ix_client_todos_open ON public.client_todos USING btree (done_utc, deleted_utc, due_utc);

CREATE INDEX ix_client_todos_owner ON public.client_todos USING btree (owner);

CREATE INDEX ix_clientdb_change_log_table_at ON public.clientdb_change_log USING btree (table_name, at);

CREATE INDEX ix_clientdb_change_log_txid ON public.clientdb_change_log USING btree (txid);

CREATE INDEX ix_matter_children_child_name_trgm ON public.matter_children USING gin (child_name public.gin_trgm_ops);

CREATE INDEX ix_matter_children_client_person ON public.matter_children USING btree (client_person_id);

CREATE INDEX ix_matter_children_respondent_party ON public.matter_children USING btree (respondent_party_id);

CREATE INDEX ix_matter_chronology_events_matter_id ON public.matter_chronology_events USING btree (matter_id);

CREATE INDEX ix_matter_hearing_events_hearing ON public.matter_hearing_events USING btree (hearing_id, at_utc);

CREATE INDEX ix_matter_hearings_date ON public.matter_hearings USING btree (hearing_date);

CREATE INDEX ix_matter_hearings_matter ON public.matter_hearings USING btree (matter_id);

CREATE INDEX ix_matter_hearings_review ON public.matter_hearings USING btree (review_state);

CREATE INDEX ix_matter_incidents_matter_id ON public.matter_incidents USING btree (matter_id);

CREATE INDEX ix_matter_live_status_matter_id ON public.matter_live_status USING btree (matter_id);

CREATE INDEX ix_matter_milestones_milestone ON public.matter_milestones USING btree (milestone, at_utc);

CREATE INDEX ix_matter_parties_address_text_trgm ON public.matter_parties USING gin (address_text public.gin_trgm_ops);

CREATE INDEX ix_matter_parties_display_name_trgm ON public.matter_parties USING gin (display_name public.gin_trgm_ops);

CREATE INDEX ix_matter_parties_dob_iso_trgm ON public.matter_parties USING gin (dob_iso public.gin_trgm_ops);

CREATE INDEX ix_matter_parties_email_primary_dotless ON public.matter_parties USING btree (replace(lower(TRIM(BOTH FROM email_primary)), '.'::text, ''::text));

CREATE INDEX ix_matter_parties_email_primary_lower ON public.matter_parties USING btree (lower(TRIM(BOTH FROM email_primary)));

CREATE INDEX ix_matter_parties_email_primary_trgm ON public.matter_parties USING gin (email_primary public.gin_trgm_ops);

CREATE INDEX ix_matter_parties_matter_id ON public.matter_parties USING btree (matter_id);

CREATE INDEX ix_matter_parties_phone_digits_trgm ON public.matter_parties USING gin (phone_digits public.gin_trgm_ops);

CREATE INDEX ix_matter_references_matter_id ON public.matter_references USING btree (matter_id);

CREATE INDEX ix_matter_references_ref_value_normalised_trgm ON public.matter_references USING gin (ref_value_normalised public.gin_trgm_ops);

CREATE INDEX ix_matter_references_ref_value_trgm ON public.matter_references USING gin (ref_value public.gin_trgm_ops);

CREATE INDEX ix_matter_virtual_scans_document ON public.matter_virtual_scans USING btree (matter_id, document_id, date_received);

CREATE INDEX ix_matter_virtual_scans_matter ON public.matter_virtual_scans USING btree (matter_id, pressed_utc);

CREATE INDEX ix_matters_canonical_name_trgm ON public.matters USING gin (canonical_name public.gin_trgm_ops);

CREATE INDEX ix_matters_ccl_generated_at ON public.matters USING btree (ccl_generated_at);

CREATE INDEX ix_matters_company_reference_trgm ON public.matters USING gin (company_reference public.gin_trgm_ops);

CREATE INDEX ix_matters_primary_person_id ON public.matters USING btree (primary_person_id);

CREATE INDEX ix_notification_state_user ON public.notification_state USING btree (user_key, state);

CREATE INDEX ix_people_canonical_name_trgm ON public.people USING gin (canonical_name public.gin_trgm_ops);

CREATE INDEX ix_people_dob_iso_trgm ON public.people USING gin (dob_iso public.gin_trgm_ops);

CREATE INDEX ix_people_email_primary_dotless ON public.people USING btree (replace(lower(TRIM(BOTH FROM email_primary)), '.'::text, ''::text));

CREATE INDEX ix_people_email_primary_lower ON public.people USING btree (lower(TRIM(BOTH FROM email_primary)));

CREATE INDEX ix_people_email_primary_trgm ON public.people USING gin (email_primary public.gin_trgm_ops);

CREATE INDEX ix_people_phone_digits_trgm ON public.people USING gin (phone_digits public.gin_trgm_ops);

CREATE INDEX ix_person_aliases_alias_text_trgm ON public.person_aliases USING gin (alias_text public.gin_trgm_ops);

CREATE INDEX ix_person_aliases_person_id ON public.person_aliases USING btree (person_id);

CREATE UNIQUE INDEX ux_attention_items_message ON public.attention_items USING btree (message_key);

CREATE UNIQUE INDEX ux_client_todos_source ON public.client_todos USING btree (source, source_ref) WHERE (source_ref <> ''::text);

CREATE UNIQUE INDEX ux_matter_billing_items_work ON public.matter_billing_items USING btree (matter_id, work_id, COALESCE(tbc_category, category)) WHERE ((work_id IS NOT NULL) AND (work_id <> ''::text));

CREATE UNIQUE INDEX ux_matter_hearing_leads_message ON public.matter_hearing_leads USING btree (source_message_id);

CREATE UNIQUE INDEX ux_matter_hearings_case_date_live ON public.matter_hearings USING btree (case_ref, hearing_date) WHERE ((case_ref <> ''::text) AND (status = 'scheduled'::text));

CREATE UNIQUE INDEX ux_matter_hearings_matter_date_live ON public.matter_hearings USING btree (matter_id, hearing_date) WHERE ((case_ref = ''::text) AND (status = 'scheduled'::text) AND (matter_id IS NOT NULL));

CREATE UNIQUE INDEX ux_matter_hearings_uid ON public.matter_hearings USING btree (hearing_uid);

CREATE UNIQUE INDEX ux_matter_order_types_matter_code ON public.matter_order_types USING btree (matter_id, order_type_code);

CREATE UNIQUE INDEX ux_matters_company_reference ON public.matters USING btree (upper(btrim(company_reference))) WHERE ((company_reference IS NOT NULL) AND (btrim(company_reference) <> ''::text) AND (lower(btrim(company_reference)) <> ALL (ARRAY['n/a'::text, 'na'::text, 'unknown'::text, 'tbc'::text, 'withheld'::text])));

CREATE INDEX ix_telemetry_client_search_events_recorded_at ON telemetry.client_search_events USING btree (recorded_at);

CREATE INDEX ix_telemetry_runtime_activation_events_run_utc ON telemetry.runtime_activation_events USING btree (run_utc DESC);

CREATE INDEX ix_telemetry_runtime_event_hourly_updated_utc ON telemetry.runtime_event_hourly USING btree (updated_utc DESC);

CREATE INDEX ix_telemetry_session_events_session ON telemetry.session_events USING btree (session_id);

CREATE INDEX ix_telemetry_session_events_timestamp ON telemetry.session_events USING btree ("timestamp");

CREATE INDEX ix_telemetry_startup_scorecards_summary_run_utc ON telemetry.startup_scorecards_summary USING btree (run_utc DESC);

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.attention_items FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('item_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.client_todos FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('todo_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.common_document_titles FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('title_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_bank_details FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('bank_detail_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_billing_items FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('item_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_children FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('child_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_chronology_events FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('event_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_folder_locations FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('matter_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_hearing_events FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('event_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_hearing_leads FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('lead_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_hearings FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('hearing_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_incidents FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('incident_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_order_types FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('matter_order_type_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_parties FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('matter_party_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_permissions FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('matter_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_references FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('reference_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matter_virtual_scans FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('scan_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.matters FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('matter_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.people FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('person_id');

CREATE TRIGGER clientdb_change_log AFTER INSERT OR DELETE OR UPDATE ON public.person_aliases FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_capture('alias_id');

CREATE TRIGGER clientdb_change_log_append_only BEFORE DELETE OR UPDATE ON public.clientdb_change_log FOR EACH ROW EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.attention_items FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.client_todos FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.clientdb_change_log FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.common_document_titles FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_bank_details FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_billing_items FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_children FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_chronology_events FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_folder_locations FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_hearing_events FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_hearing_leads FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_hearings FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_incidents FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_order_types FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_parties FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_permissions FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_references FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matter_virtual_scans FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.matters FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.people FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

CREATE TRIGGER clientdb_change_log_no_truncate BEFORE TRUNCATE ON public.person_aliases FOR EACH STATEMENT EXECUTE FUNCTION public.clientdb_change_log_refuse();

ALTER TABLE ONLY public.matter_children
    ADD CONSTRAINT matter_children_client_person_id_fkey FOREIGN KEY (client_person_id) REFERENCES public.people(person_id) ON DELETE SET NULL;

ALTER TABLE ONLY public.matter_children
    ADD CONSTRAINT matter_children_respondent_party_id_fkey FOREIGN KEY (respondent_party_id) REFERENCES public.matter_parties(matter_party_id) ON DELETE SET NULL;

ALTER TABLE ONLY public.matter_chronology_events
    ADD CONSTRAINT matter_chronology_events_matter_id_fkey FOREIGN KEY (matter_id) REFERENCES public.matters(matter_id) ON DELETE CASCADE;

ALTER TABLE ONLY public.matter_hearing_events
    ADD CONSTRAINT matter_hearing_events_hearing_id_fkey FOREIGN KEY (hearing_id) REFERENCES public.matter_hearings(hearing_id) ON DELETE CASCADE;

ALTER TABLE ONLY public.matter_hearings
    ADD CONSTRAINT matter_hearings_matter_id_fkey FOREIGN KEY (matter_id) REFERENCES public.matters(matter_id) ON DELETE SET NULL;

ALTER TABLE ONLY public.matter_incidents
    ADD CONSTRAINT matter_incidents_matter_id_fkey FOREIGN KEY (matter_id) REFERENCES public.matters(matter_id) ON DELETE CASCADE;
