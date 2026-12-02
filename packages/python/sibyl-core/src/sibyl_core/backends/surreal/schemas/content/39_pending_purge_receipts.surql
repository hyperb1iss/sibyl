-- A purged capture's audit receipt, written in the statement that deletes the
-- capture and cleared once the receipt lands in the auth store.
DEFINE TABLE IF NOT EXISTS pending_purge_receipts SCHEMAFULL;
ALTER TABLE IF EXISTS pending_purge_receipts SCHEMAFULL;
ALTER TABLE IF EXISTS pending_purge_receipts PERMISSIONS NONE;
DEFINE FIELD IF NOT EXISTS uuid ON pending_purge_receipts TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON pending_purge_receipts TYPE string;
DEFINE FIELD IF NOT EXISTS principal_id ON pending_purge_receipts TYPE string;
DEFINE FIELD IF NOT EXISTS deleted_at ON pending_purge_receipts TYPE datetime;
DEFINE FIELD IF NOT EXISTS purge_after ON pending_purge_receipts TYPE datetime;
DEFINE FIELD IF NOT EXISTS purged_at ON pending_purge_receipts TYPE datetime;
DEFINE INDEX IF NOT EXISTS pending_purge_receipt_capture ON pending_purge_receipts FIELDS uuid;
