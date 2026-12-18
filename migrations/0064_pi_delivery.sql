ALTER TABLE rfid_events ADD COLUMN delivery_id TEXT;
CREATE UNIQUE INDEX idx_rfid_delivery ON rfid_events(delivery_id) WHERE delivery_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_member_barcode_upper ON members(UPPER(barcode_id));
CREATE INDEX IF NOT EXISTS idx_asset_barcode_upper ON assets(UPPER(barcode_id));
