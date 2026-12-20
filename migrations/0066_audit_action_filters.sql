-- Cover the action picker in both admin and staff-scoped views.
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action);
CREATE INDEX IF NOT EXISTS idx_audit_staff_action ON audit_log(staff_id, action);
