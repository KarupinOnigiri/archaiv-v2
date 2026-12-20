-- Serve the first history page directly in time order without sorting every loan.
CREATE INDEX IF NOT EXISTS idx_transactions_member_time ON transactions(member_id, time_out);
CREATE INDEX IF NOT EXISTS idx_transactions_asset_time ON transactions(asset_id, time_out);
