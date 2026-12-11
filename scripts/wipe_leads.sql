-- ----------------------------------------------------------------------------
-- WIPE ALL LEADS
-- ----------------------------------------------------------------------------
-- Purpose: hard-delete every row in `leads`, along with polymorphic references
-- (activities, messages, documents, notifications) and any tasks that were
-- linked to a lead.
--
-- USAGE:
--   1. Take a database backup first. This is irreversible.
--   2. Run this file via psql:    \i scripts/wipe_leads.sql
--   3. Review the counts that print between BEGIN and the deletes.
--   4. If everything looks right, change the final `ROLLBACK;` to `COMMIT;`
--      and re-run.
--
-- Notes:
--  * `conversions` and `cadence_runs` cascade via FK ON DELETE CASCADE, so
--    they don't need explicit handling.
--  * Tasks linked to leads (entity_type='lead') are unlinked, not deleted —
--    the task itself may still be useful. Change to DELETE if you want them
--    gone too.
-- ----------------------------------------------------------------------------

BEGIN;

-- Preview counts
SELECT 'leads' AS table_name, COUNT(*) AS row_count FROM leads
UNION ALL SELECT 'activities (lead)', COUNT(*) FROM activities WHERE entity_type = 'lead'
UNION ALL SELECT 'messages (lead)',   COUNT(*) FROM messages   WHERE entity_type = 'lead'
UNION ALL SELECT 'documents (lead)',  COUNT(*) FROM documents  WHERE entity_type = 'lead'
UNION ALL SELECT 'notifications (lead)', COUNT(*) FROM notifications WHERE entity_type = 'lead'
UNION ALL SELECT 'tasks (linked to lead)', COUNT(*) FROM tasks WHERE entity_type = 'lead';

-- Polymorphic cleanups
DELETE FROM activities    WHERE entity_type = 'lead';
DELETE FROM messages      WHERE entity_type = 'lead';
DELETE FROM documents     WHERE entity_type = 'lead';
DELETE FROM notifications WHERE entity_type = 'lead';

-- Unlink (don't delete) tasks that pointed at a lead. Tasks may still be
-- useful as standalone records; the polymorphic link is just nulled out.
UPDATE tasks SET entity_type = NULL, entity_id = NULL WHERE entity_type = 'lead';

-- The main wipe. FK cascades take care of conversions + cadence_runs.
DELETE FROM leads;

-- Post-delete verification (all should be 0).
SELECT 'leads (after)' AS table_name, COUNT(*) AS row_count FROM leads
UNION ALL SELECT 'activities (lead, after)', COUNT(*) FROM activities WHERE entity_type = 'lead'
UNION ALL SELECT 'messages (lead, after)',   COUNT(*) FROM messages   WHERE entity_type = 'lead'
UNION ALL SELECT 'documents (lead, after)',  COUNT(*) FROM documents  WHERE entity_type = 'lead'
UNION ALL SELECT 'notifications (lead, after)', COUNT(*) FROM notifications WHERE entity_type = 'lead'
UNION ALL SELECT 'tasks (still linked to lead)', COUNT(*) FROM tasks WHERE entity_type = 'lead';

-- ---- SAFETY GATE -----------------------------------------------------------
-- Default is ROLLBACK. If the preview + post-delete counts look correct,
-- change this line to `COMMIT;` and re-run the file.
-- ----------------------------------------------------------------------------
ROLLBACK;
