CREATE INDEX IF NOT EXISTS idx_assets_active_rfid_upper
ON assets(UPPER(rfid_id)) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_transactions_status_due ON transactions(status, due_date);
