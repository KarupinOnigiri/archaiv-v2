-- Existing and single-tool reservations keep a NULL group.
ALTER TABLE reservations ADD COLUMN group_id INTEGER;
CREATE INDEX idx_reservation_group ON reservations(group_id) WHERE group_id IS NOT NULL;
