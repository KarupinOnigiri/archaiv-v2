-- Default reservations list, newest window first. The rowid breaks ties.
CREATE INDEX IF NOT EXISTS idx_reservations_status_start ON reservations(status, start_at);
