-- The specifics behind gate_kind, as a small JSON object the approval surfaces
-- turn into a title, rows and a named explanation (store/approval_copy.py):
-- e.g. origin_change {"origin": "camperchamp.com.au", "host":
-- "book.camperchamp.com", "how": "moved"}. NULL for classification-gated rows,
-- taint gates (nothing to name) and rows from before this column existed.
ALTER TABLE approvals ADD COLUMN gate_detail TEXT;
