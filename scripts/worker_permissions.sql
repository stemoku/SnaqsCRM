\set ON_ERROR_STOP on
BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'snaqs_worker_access') THEN
        CREATE ROLE snaqs_worker_access NOLOGIN;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO snaqs_worker_access;
GRANT SELECT ON parser_jobs, parser_workers, parser_job_claims, parser_schedules, parser_info_retries,
    venue_recheck_targets, venue_checks, venues, sources, venue_categories, venue_source_rows TO snaqs_worker_access;
GRANT INSERT (kind, link_job_id), UPDATE (status, error) ON parser_jobs TO snaqs_worker_access;
GRANT INSERT, DELETE, UPDATE (heartbeat) ON parser_workers TO snaqs_worker_access;
GRANT INSERT, DELETE ON parser_job_claims TO snaqs_worker_access;
GRANT UPDATE (last_slot, last_result) ON parser_schedules TO snaqs_worker_access;
GRANT SELECT, INSERT ON parser_station_links, parser_station_positions, parser_cards, parser_link_failures,
    parser_log_chunks, parser_screenshots TO snaqs_worker_access;
GRANT UPDATE (position, link) ON parser_station_positions TO snaqs_worker_access;
GRANT DELETE ON parser_link_failures TO snaqs_worker_access;
GRANT INSERT ON venue_checks, sources, venue_categories, venue_source_rows TO snaqs_worker_access;
GRANT DELETE ON venue_categories TO snaqs_worker_access;
GRANT UPDATE (bar_id) ON venue_source_rows TO snaqs_worker_access;
GRANT INSERT (identity, name, address, website, ypage, rating, rating_count, phone, social, opening_hours,
    search_text, created_at, updated_at),
    UPDATE (identity, name, address, website, ypage, rating, rating_count, phone, social, opening_hours,
    search_text, updated_at) ON venues TO snaqs_worker_access;
GRANT USAGE ON SEQUENCE parser_jobs_id_seq, venues_id_seq TO snaqs_worker_access;
GRANT USAGE ON SEQUENCE parser_cards_id_seq, parser_link_failures_id_seq, parser_log_chunks_id_seq
    TO snaqs_worker_access;

COMMIT;
