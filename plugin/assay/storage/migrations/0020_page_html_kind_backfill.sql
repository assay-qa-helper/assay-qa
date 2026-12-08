-- Page HTML stored before evidence had a kind (or attached without one) is page HTML: mark it so the tracker
-- guard keeps it inside Assay. The stored content is not changed.
UPDATE evidence SET kind = 'page_html' WHERE kind IS NULL AND media_type = 'text/html';
