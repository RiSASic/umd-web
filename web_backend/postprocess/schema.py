"""Additive Web schema 13. Existing Stage 1 tables remain unchanged."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS media_jobs(
 id TEXT PRIMARY KEY, job_type TEXT, input_ids_json TEXT, params_json TEXT,
 processor_id INTEGER, remote_job_id TEXT, callback_token_hash TEXT,
 progress INTEGER DEFAULT 0, status TEXT, output_task_ids_json TEXT DEFAULT '[]',
 output_files_json TEXT DEFAULT '[]', error_msg TEXT DEFAULT '',
 created_at REAL, updated_at REAL, finished_at REAL);
CREATE INDEX IF NOT EXISTS mj_ready ON media_jobs(status,created_at);
CREATE TABLE IF NOT EXISTS postprocess_rules(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, priority INTEGER, match_partition_id INTEGER,
 match_site TEXT, match_ext TEXT, enable_nfo INTEGER, enable_cbz INTEGER,
 enable_text_export INTEGER, processor_id INTEGER, processor_preset TEXT,
 include_sidecars_in_archive INTEGER, enabled INTEGER);
CREATE TABLE IF NOT EXISTS image_batches(task_id TEXT PRIMARY KEY, batch_id TEXT, created_at REAL);
CREATE INDEX IF NOT EXISTS image_batch ON image_batches(batch_id);
CREATE TABLE IF NOT EXISTS media_limits(id INTEGER PRIMARY KEY, max_concurrency INTEGER);
INSERT OR IGNORE INTO media_limits VALUES(1,1);
CREATE TABLE IF NOT EXISTS external_processors(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, base_url TEXT, auth_header_ref BLOB,
 callback_mode TEXT, presets_json TEXT, allowed_exts_json TEXT, output_subdir TEXT,
 timeout_sec INTEGER, allow_private_net INTEGER, enabled INTEGER, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS external_downloaders(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, type TEXT, base_url TEXT, credential_ref BLOB,
 default_category TEXT, default_save_path TEXT, default_tags TEXT, allow_private_net INTEGER,
 is_default_bt INTEGER, enabled INTEGER, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS delegated_tasks(
 id INTEGER PRIMARY KEY AUTOINCREMENT, downloader_id INTEGER, source_url TEXT, title TEXT,
 category TEXT, save_path TEXT, remote_ref TEXT, status TEXT, error_msg TEXT, created_at REAL);
"""
