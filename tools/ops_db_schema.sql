
CREATE TABLE IF NOT EXISTS ops_schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS onedrive_items (
    item_id TEXT NOT NULL,
    drive_id TEXT NOT NULL,
    parent_item_id TEXT,
    root_name TEXT NOT NULL,
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    item_type TEXT NOT NULL CHECK (item_type IN ('folder', 'file')),
    modified_utc TEXT,
    size_bytes INTEGER,
    deleted_at_utc TEXT,
    last_seen_utc TEXT NOT NULL,
    name_normalised TEXT NOT NULL,
    path_normalised TEXT NOT NULL,
    PRIMARY KEY (drive_id, item_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_onedrive_items_path
    ON onedrive_items(path COLLATE NOCASE);

CREATE INDEX IF NOT EXISTS idx_onedrive_items_item_id
    ON onedrive_items(item_id);

CREATE INDEX IF NOT EXISTS idx_onedrive_items_parent
    ON onedrive_items(drive_id, parent_item_id, item_type);

CREATE INDEX IF NOT EXISTS idx_onedrive_items_path_lookup
    ON onedrive_items(path_normalised);

CREATE INDEX IF NOT EXISTS idx_onedrive_items_name_lookup
    ON onedrive_items(name_normalised);

CREATE INDEX IF NOT EXISTS idx_onedrive_items_root_seen
    ON onedrive_items(root_name, last_seen_utc);

CREATE TABLE IF NOT EXISTS matter_onedrive_roots (
    matter_id TEXT PRIMARY KEY,
    drive_id TEXT,
    folder_item_id TEXT,
    folder_path TEXT,
    root_name TEXT,
    source TEXT NOT NULL,
    verified_at TEXT NOT NULL,
    created_utc TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_matter_onedrive_roots_item
    ON matter_onedrive_roots(drive_id, folder_item_id);

CREATE INDEX IF NOT EXISTS idx_matter_onedrive_roots_path
    ON matter_onedrive_roots(folder_path COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS matter_permissions (
    matter_id TEXT PRIMARY KEY,
    allow_email_print INTEGER,
    email_print_set_at TEXT,
    email_print_set_by TEXT,
    allow_sos_to_court_draft INTEGER,
    sos_to_court_draft_set_at TEXT,
    sos_to_court_draft_set_by TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_matter_permissions_email_print
    ON matter_permissions(allow_email_print);

CREATE TABLE IF NOT EXISTS matter_work_log (
    work_id TEXT PRIMARY KEY,
    matter_id TEXT NOT NULL,
    work_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'completed'
        CHECK (status IN ('completed', 'draft', 'superseded')),
    performed_by TEXT,
    performed_on_host TEXT,
    occurred_at TEXT NOT NULL,
    reference TEXT,
    artefact_url TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_matter_work_log_matter
    ON matter_work_log(matter_id, work_type, occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_matter_work_log_occurred
    ON matter_work_log(occurred_at DESC);

CREATE TABLE IF NOT EXISTS client_edit_history (
    edit_id TEXT PRIMARY KEY,
    matter_id TEXT NOT NULL,
    field_name TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT NOT NULL,
    note TEXT,
    edited_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_client_edit_history_matter
    ON client_edit_history(matter_id, created_at DESC);

CREATE TABLE IF NOT EXISTS ms_audit_events (
    id TEXT PRIMARY KEY,
    created_utc TEXT NOT NULL,
    workload TEXT NOT NULL,
    operation TEXT NOT NULL,
    user_upn TEXT,
    user_type TEXT,
    app_id TEXT,
    client_ip TEXT,
    source_path TEXT,
    dest_path TEXT,
    source_name TEXT,
    dest_name TEXT,
    site_url TEXT,
    detail_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_ms_audit_events_time ON ms_audit_events(created_utc DESC);
CREATE INDEX IF NOT EXISTS idx_ms_audit_events_ip ON ms_audit_events(client_ip, created_utc);

CREATE TABLE IF NOT EXISTS ms_signins (
    id TEXT PRIMARY KEY,
    created_utc TEXT NOT NULL,
    user_upn TEXT,
    result TEXT NOT NULL,
    error_code TEXT,
    client_ip TEXT,
    app_id TEXT,
    user_agent TEXT,
    request_type TEXT,
    os TEXT,
    browser TEXT
);
CREATE INDEX IF NOT EXISTS idx_ms_signins_time ON ms_signins(created_utc DESC);
CREATE INDEX IF NOT EXISTS idx_ms_signins_ip ON ms_signins(client_ip, created_utc);

CREATE TABLE IF NOT EXISTS matter_markers (
    matter_id TEXT NOT NULL,
    marker TEXT NOT NULL,
    item_id TEXT NOT NULL,
    drive_id TEXT NOT NULL,
    web_url TEXT NOT NULL,
    date TEXT NOT NULL,
    checked_utc TEXT NOT NULL,
    PRIMARY KEY (matter_id, marker)
);

CREATE TABLE IF NOT EXISTS matter_legal_aid (
    matter_id TEXT PRIMARY KEY,
    benefits_decision TEXT NOT NULL DEFAULT '',
    app_item_id TEXT NOT NULL DEFAULT '',
    app_drive_id TEXT NOT NULL DEFAULT '',
    app_name TEXT NOT NULL DEFAULT '',
    app_path TEXT NOT NULL DEFAULT '',
    app_url TEXT NOT NULL DEFAULT '',
    app_found_utc TEXT NOT NULL DEFAULT '',
    envelope_id TEXT NOT NULL DEFAULT '',
    sent_utc TEXT NOT NULL DEFAULT '',
    sent_by TEXT NOT NULL DEFAULT '',
    signed_item_id TEXT NOT NULL DEFAULT '',
    signed_drive_id TEXT NOT NULL DEFAULT '',
    signed_name TEXT NOT NULL DEFAULT '',
    signed_url TEXT NOT NULL DEFAULT '',
    signed_utc TEXT NOT NULL DEFAULT '',
    problem TEXT NOT NULL DEFAULT '',
    updated_utc TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS an_backups (
    matter_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS form_draft_backups (
    matter_id TEXT NOT NULL,
    form_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    updated_utc TEXT NOT NULL,
    PRIMARY KEY (matter_id, form_id)
);

CREATE TABLE IF NOT EXISTS matter_flags (
    matter_id TEXT NOT NULL,
    flag_name TEXT NOT NULL,
    is_set INTEGER NOT NULL DEFAULT 0,
    set_by TEXT,
    set_at TEXT,
    PRIMARY KEY (matter_id, flag_name)
);

CREATE TABLE IF NOT EXISTS user_matter_flags (
    user_key TEXT NOT NULL,
    matter_id TEXT NOT NULL,
    flag_name TEXT NOT NULL,
    set_at TEXT NOT NULL,
    reason TEXT,
    PRIMARY KEY (user_key, matter_id, flag_name)
);
CREATE INDEX IF NOT EXISTS idx_user_matter_flags_matter ON user_matter_flags(matter_id);

CREATE TABLE IF NOT EXISTS audit_folder_flags (
    flag_id INTEGER PRIMARY KEY AUTOINCREMENT,
    book TEXT NOT NULL,
    client TEXT NOT NULL,
    item_key TEXT NOT NULL,
    path TEXT NOT NULL,
    item_type TEXT NOT NULL,
    flagged_by TEXT NOT NULL,
    flagged_at TEXT NOT NULL,
    note TEXT,
    cleared_by TEXT,
    cleared_at TEXT,
    kind TEXT NOT NULL DEFAULT 'person'
);
CREATE INDEX IF NOT EXISTS idx_audit_folder_flags_client ON audit_folder_flags(book, client);

CREATE TABLE IF NOT EXISTS test_clients (
    matter_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL DEFAULT '',
    marked_by TEXT NOT NULL,
    marked_utc TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS test_clients_fixed BEFORE UPDATE ON test_clients
BEGIN
    SELECT RAISE(ABORT, 'a test client is fixed at creation');
END;

CREATE TABLE IF NOT EXISTS pending_new_clients (
    pending_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_utc TEXT NOT NULL,
    created_by TEXT NOT NULL,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL,
    category_key TEXT NOT NULL,
    category_label TEXT NOT NULL DEFAULT '',
    folder_path TEXT NOT NULL,
    extra_forms TEXT NOT NULL DEFAULT '[]',
    envelope_ids TEXT NOT NULL DEFAULT '{}',
    draft_id TEXT NOT NULL DEFAULT '',
    draft_web_link TEXT NOT NULL DEFAULT '',
    draft_subject TEXT NOT NULL DEFAULT '',
    test_requested INTEGER NOT NULL DEFAULT 0,
    test_marked_by TEXT NOT NULL DEFAULT '',
    test_requested_utc TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'creating', 'created', 'cancelled')),
    matter_id TEXT NOT NULL DEFAULT '',
    email_sent_utc TEXT NOT NULL DEFAULT '',
    returned TEXT NOT NULL DEFAULT '[]',
    created_matter_utc TEXT NOT NULL DEFAULT '',
    cancelled_by TEXT NOT NULL DEFAULT '',
    cancelled_utc TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    updated_utc TEXT NOT NULL DEFAULT '',
    request_id TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'done',
    working_since TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    alert30_utc TEXT NOT NULL DEFAULT '',
    alert60_utc TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_pending_new_clients_status ON pending_new_clients(status);
CREATE TRIGGER IF NOT EXISTS pending_new_clients_test_tick_fixed
BEFORE UPDATE OF test_requested, test_marked_by, test_requested_utc ON pending_new_clients
WHEN NEW.test_requested IS NOT OLD.test_requested
  OR NEW.test_marked_by IS NOT OLD.test_marked_by
  OR NEW.test_requested_utc IS NOT OLD.test_requested_utc
BEGIN
    SELECT RAISE(ABORT, 'the test tick is fixed at the press');
END;

CREATE TABLE IF NOT EXISTS removed_clients (
    removal_id INTEGER PRIMARY KEY AUTOINCREMENT,
    matter_id TEXT NOT NULL,
    client_name TEXT NOT NULL DEFAULT '',
    is_test INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    removed_by TEXT NOT NULL,
    removed_utc TEXT NOT NULL,
    folder_from TEXT NOT NULL DEFAULT '',
    folder_to TEXT NOT NULL DEFAULT '',
    actions TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'removed',
    restored_by TEXT NOT NULL DEFAULT '',
    restored_utc TEXT NOT NULL DEFAULT '',
    purged_utc TEXT NOT NULL DEFAULT '',
    purge_note TEXT NOT NULL DEFAULT '',
    merged_into TEXT NOT NULL DEFAULT ''
);
DROP INDEX IF EXISTS idx_removed_clients_open;
CREATE UNIQUE INDEX IF NOT EXISTS idx_removed_clients_hidden
    ON removed_clients(matter_id) WHERE state IN ('removed', 'purged', 'merged');

CREATE TABLE IF NOT EXISTS not_duplicates (
    matter_a TEXT NOT NULL,
    matter_b TEXT NOT NULL,
    marked_by TEXT NOT NULL,
    marked_utc TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (matter_a, matter_b)
);

CREATE TABLE IF NOT EXISTS field_review_flags (
    review_id TEXT PRIMARY KEY,
    matter_id TEXT NOT NULL,
    client_name TEXT,
    field_name TEXT NOT NULL,
    field_label TEXT NOT NULL,
    value_snapshot TEXT,
    note TEXT,
    flagged_by TEXT NOT NULL,
    flagged_at TEXT NOT NULL,
    resolved_by TEXT,
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_field_review_flags_matter
    ON field_review_flags(matter_id, field_name);

CREATE INDEX IF NOT EXISTS idx_field_review_flags_open
    ON field_review_flags(resolved_at, flagged_at DESC);

CREATE TABLE IF NOT EXISTS matter_billing_items (
    item_id TEXT PRIMARY KEY,
    matter_id TEXT NOT NULL,
    item_date TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    quantity TEXT NOT NULL DEFAULT '1',
    minutes INTEGER NOT NULL DEFAULT 0,
    rate TEXT NOT NULL,
    net_amount TEXT NOT NULL,
    vat_amount TEXT NOT NULL,
    work_id TEXT,
    case_ref TEXT,
    source_file TEXT,
    client_name TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_matter_billing_items_matter
    ON matter_billing_items(matter_id, item_date);

CREATE TABLE IF NOT EXISTS matter_routing_context (
    matter_id TEXT PRIMARY KEY,
    folder_path TEXT,
    root_name TEXT,
    folder_bucket TEXT NOT NULL DEFAULT 'unknown',
    owner_bucket TEXT NOT NULL DEFAULT 'standard',
    lifecycle TEXT NOT NULL DEFAULT 'unknown',
    attention_policy TEXT NOT NULL DEFAULT 'standard',
    priority TEXT NOT NULL DEFAULT 'normal',
    snoozed_until_utc TEXT,
    muted_at_utc TEXT,
    mute_reason TEXT,
    source TEXT NOT NULL,
    computed_utc TEXT NOT NULL,
    created_utc TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_matter_routing_context_bucket
    ON matter_routing_context(folder_bucket, lifecycle, owner_bucket);

CREATE INDEX IF NOT EXISTS idx_matter_routing_context_attention
    ON matter_routing_context(attention_policy, priority);

CREATE TABLE IF NOT EXISTS an_letter_meta (
    draft_id TEXT PRIMARY KEY,
    doc_kind TEXT,
    pages INTEGER,
    letter_item_id TEXT,
    note_item_id TEXT,
    pair_key TEXT,
    linked_draft_id TEXT,
    auto_activity TEXT
);

CREATE TABLE IF NOT EXISTS an_drafts (
    draft_id TEXT PRIMARY KEY,
    matter_id TEXT NOT NULL,
    ticks_json TEXT NOT NULL,
    note_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'committed', 'draft')),
    created_utc TEXT NOT NULL,
    committed_utc TEXT,
    an_output_path TEXT,
    billing_item_id TEXT,
    billing_deleted_utc TEXT
);

CREATE INDEX IF NOT EXISTS idx_an_drafts_matter
    ON an_drafts(matter_id, status);

CREATE TABLE IF NOT EXISTS robot_notices (
    notice_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    matter_id TEXT NOT NULL DEFAULT '',
    client_name TEXT NOT NULL DEFAULT '',
    dedupe_key TEXT NOT NULL DEFAULT '',
    created_utc TEXT NOT NULL,
    resolved_utc TEXT,
    resolved_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_robot_notices_open
    ON robot_notices(resolved_utc, created_utc);

CREATE TABLE IF NOT EXISTS pipeline_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_matter_mode (
    matter_id TEXT PRIMARY KEY,
    setting TEXT NOT NULL,
    set_by TEXT NOT NULL,
    set_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_events (
    event_id TEXT PRIMARY KEY,
    matter_id TEXT NOT NULL,
    step TEXT NOT NULL,
    status TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    by_name TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'manual',
    created_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pipeline_events_matter
    ON pipeline_events(matter_id, created_utc);

CREATE TABLE IF NOT EXISTS pipeline_step_claims (
    matter_id TEXT NOT NULL,
    step TEXT NOT NULL,
    token TEXT NOT NULL,
    by_name TEXT NOT NULL DEFAULT '',
    claimed_utc TEXT NOT NULL,
    PRIMARY KEY (matter_id, step)
);

CREATE TABLE IF NOT EXISTS pipeline_step_done (
    matter_id TEXT NOT NULL,
    step TEXT NOT NULL,
    view_json TEXT NOT NULL,
    checked_utc TEXT NOT NULL,
    PRIMARY KEY (matter_id, step)
);

CREATE TABLE IF NOT EXISTS pipeline_step_seen (
    matter_id TEXT NOT NULL,
    step TEXT NOT NULL,
    view_json TEXT NOT NULL,
    checked_utc TEXT NOT NULL,
    PRIMARY KEY (matter_id, step)
);

CREATE TABLE IF NOT EXISTS pipeline_triggers (
    trigger_id INTEGER PRIMARY KEY AUTOINCREMENT,
    matter_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('court_reply', 'sos')),
    message_id TEXT NOT NULL UNIQUE,
    conversation_id TEXT NOT NULL DEFAULT '',
    received_utc TEXT NOT NULL DEFAULT '',
    match_reasons TEXT NOT NULL DEFAULT '[]',
    consumed_utc TEXT,
    created_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pipeline_triggers_matter
    ON pipeline_triggers(matter_id, kind, consumed_utc);

CREATE TABLE IF NOT EXISTS pipeline_service_recipients (
    recipient_id INTEGER PRIMARY KEY AUTOINCREMENT,
    matter_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    added_by TEXT NOT NULL,
    added_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pipeline_service_recipients_matter
    ON pipeline_service_recipients(matter_id);

CREATE TABLE IF NOT EXISTS pipeline_board_removed (
    matter_id TEXT PRIMARY KEY,
    removed_by TEXT NOT NULL,
    removed_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_board_sunk (
    matter_id TEXT PRIMARY KEY,
    sunk_by TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    sunk_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_wetransfer_grants (
    matter_id TEXT PRIMARY KEY,
    granted_by TEXT NOT NULL,
    granted_utc TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS pipeline_auto_send_dismissals (
    item_id TEXT PRIMARY KEY,
    dismissed_by TEXT NOT NULL,
    dismissed_utc TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS court_ws_dealt_with (
    finding_id TEXT PRIMARY KEY,
    dealt_by TEXT NOT NULL,
    dealt_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_chaser_drafts (
    source_ref TEXT PRIMARY KEY,
    made_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_client_nudges (
    nudge_id INTEGER PRIMARY KEY AUTOINCREMENT,
    matter_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    doc TEXT NOT NULL DEFAULT '',
    nudged_by TEXT NOT NULL,
    nudged_utc TEXT NOT NULL,
    draft_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_pipeline_client_nudges_matter
    ON pipeline_client_nudges(matter_id, doc, nudged_utc);

CREATE TABLE IF NOT EXISTS pipeline_unsigned_reminders (
    reminder_id INTEGER PRIMARY KEY AUTOINCREMENT,
    envelope_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    matter_id TEXT NOT NULL DEFAULT '',
    doc TEXT NOT NULL DEFAULT '',
    made_utc TEXT NOT NULL,
    draft_id TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    UNIQUE (envelope_id, stage)
);

CREATE TABLE IF NOT EXISTS pipeline_court_chasers (
    chaser_id INTEGER PRIMARY KEY AUTOINCREMENT,
    matter_id TEXT NOT NULL,
    anchor TEXT NOT NULL,
    made_utc TEXT NOT NULL,
    draft_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'claimed',
    note TEXT NOT NULL DEFAULT '',
    UNIQUE (matter_id, anchor)
);

CREATE TABLE IF NOT EXISTS matter_sync_scan (
    matter_id TEXT PRIMARY KEY,
    level INTEGER NOT NULL,
    start_at TEXT NOT NULL,
    attention INTEGER NOT NULL,
    scanned_utc TEXT NOT NULL,
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    baseline_json TEXT NOT NULL DEFAULT '{}',
    regressions_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS pipeline_amend_rounds (
    round_id INTEGER PRIMARY KEY AUTOINCREMENT,
    matter_id TEXT NOT NULL,
    round_no INTEGER NOT NULL,
    status TEXT NOT NULL,
    email_text TEXT NOT NULL DEFAULT '',
    review_json TEXT NOT NULL DEFAULT '{}',
    prepared_by TEXT NOT NULL,
    prepared_utc TEXT NOT NULL,
    decided_by TEXT NOT NULL DEFAULT '',
    decided_utc TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_pipeline_amend_rounds_matter
    ON pipeline_amend_rounds(matter_id, round_no);

CREATE TABLE IF NOT EXISTS pipeline_sent_watch (
    watch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    matter_id TEXT NOT NULL,
    step TEXT NOT NULL,
    round INTEGER NOT NULL DEFAULT 0,
    class TEXT NOT NULL DEFAULT '',
    draft_id TEXT NOT NULL,
    internet_message_id TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    recipients TEXT NOT NULL DEFAULT '[]',
    web_link TEXT NOT NULL DEFAULT '',
    auto_send INTEGER NOT NULL DEFAULT 0,
    created_utc TEXT NOT NULL,
    sent_utc TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    stopped_reason TEXT NOT NULL DEFAULT '',
    armed_utc TEXT,
    sends_at TEXT,
    arm_note TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_pipeline_sent_watch_msgid
    ON pipeline_sent_watch(internet_message_id);
CREATE INDEX IF NOT EXISTS idx_pipeline_sent_watch_draft
    ON pipeline_sent_watch(draft_id);

CREATE TABLE IF NOT EXISTS activity_log_views (
    view_id INTEGER PRIMARY KEY AUTOINCREMENT,
    matter_id TEXT NOT NULL,
    viewer TEXT NOT NULL,
    viewed_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_activity_log_views_matter
    ON activity_log_views(matter_id, viewed_utc);

CREATE TABLE IF NOT EXISTS matter_file_provenance (
    provenance_id INTEGER PRIMARY KEY AUTOINCREMENT,
    matter_id TEXT NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '',
    round INTEGER NOT NULL DEFAULT 0,
    envelope_id TEXT NOT NULL DEFAULT '',
    documenso_document_id TEXT NOT NULL DEFAULT '',
    drive_item_id TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    saved_utc TEXT NOT NULL,
    saved_by TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_matter_file_provenance_matter
    ON matter_file_provenance(matter_id, saved_utc);

CREATE TABLE IF NOT EXISTS pipeline_sent_links (
    matter_id TEXT NOT NULL,
    step TEXT NOT NULL,
    round INTEGER NOT NULL DEFAULT 0,
    draft_message_id TEXT NOT NULL DEFAULT '',
    sent_message_id TEXT NOT NULL DEFAULT '',
    sent_internet_message_id TEXT NOT NULL DEFAULT '',
    sent_utc TEXT NOT NULL DEFAULT '',
    how TEXT NOT NULL,
    source TEXT NOT NULL,
    recorded_utc TEXT NOT NULL,
    PRIMARY KEY (matter_id, step, round)
);

CREATE TABLE IF NOT EXISTS matter_audits (
    matter_id TEXT NOT NULL,
    review_date TEXT NOT NULL,
    answers TEXT NOT NULL,
    saved_by TEXT NOT NULL,
    saved_utc TEXT NOT NULL,
    first_saved_by TEXT NOT NULL,
    first_saved_utc TEXT NOT NULL,
    saves INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (matter_id, review_date)
);

CREATE TABLE IF NOT EXISTS matter_conflict_checks (
    matter_id TEXT NOT NULL,
    run_utc TEXT NOT NULL,
    run_by TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY (matter_id, run_utc)
);

CREATE TABLE IF NOT EXISTS client_email_confirmations (
    matter_id TEXT NOT NULL,
    address TEXT NOT NULL,
    confirmed_by TEXT NOT NULL,
    confirmed_utc TEXT NOT NULL,
    PRIMARY KEY (matter_id, address)
);

CREATE TABLE IF NOT EXISTS matter_category (
    matter_id TEXT PRIMARY KEY,
    colour TEXT NOT NULL,
    changed_by TEXT NOT NULL,
    changed_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS statement_replies (
    matter_id TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('approved', 'amend')),
    note TEXT NOT NULL DEFAULT '',
    recorded_by TEXT NOT NULL,
    recorded_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS statement_reply_messages (
    message_key TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('approved', 'amend')),
    recorded_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS matter_case_stage (
    matter_id TEXT PRIMARY KEY,
    stage TEXT NOT NULL,
    set_by TEXT NOT NULL,
    set_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS matter_case_stage_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    matter_id TEXT NOT NULL,
    at_utc TEXT NOT NULL,
    actor TEXT NOT NULL,
    old_stage TEXT,
    new_stage TEXT
);

CREATE INDEX IF NOT EXISTS idx_matter_case_stage_events_matter
    ON matter_case_stage_events(matter_id, at_utc);

CREATE TABLE IF NOT EXISTS matter_fact_sheets (
    matter_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    sheet TEXT NOT NULL,
    made_utc TEXT NOT NULL
);
