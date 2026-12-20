-- Keyboard readers can report the last three EPC bytes as a decimal value.
CREATE INDEX IF NOT EXISTS idx_active_tag_suffix ON assets(substr(upper(rfid_id), -6))
WHERE deleted_at IS NULL AND rfid_id IS NOT NULL;
