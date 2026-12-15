-- Indexes for the per-device lookups used on every page and poll.
CREATE INDEX IF NOT EXISTS idx_manuals_device ON manuals(device_id);
CREATE INDEX IF NOT EXISTS idx_manual_pages_manual ON manual_pages(manual_id);
CREATE INDEX IF NOT EXISTS idx_chunks_device ON chunks(device_id);
CREATE INDEX IF NOT EXISTS idx_chunks_manual ON chunks(manual_id);
CREATE INDEX IF NOT EXISTS idx_specs_device ON specs(device_id);
CREATE INDEX IF NOT EXISTS idx_figures_device ON figures(device_id);
CREATE INDEX IF NOT EXISTS idx_figures_manual ON figures(manual_id);
CREATE INDEX IF NOT EXISTS idx_snapshots_device ON telemetry_snapshots(device_id);
CREATE INDEX IF NOT EXISTS idx_sessions_device ON telemetry_sessions(device_id);
CREATE INDEX IF NOT EXISTS idx_voice_device ON voice_audit_log(device_id);
