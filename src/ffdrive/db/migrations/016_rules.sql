-- Default rules for large files, the importance cut-off, skipped names, and important names.
INSERT INTO settings (name, value) VALUES
    ('large_bytes', '{"recording": 200000000, "pdf": 20000000, "document": 20000000, "image": 5000000, "other": 100000000}'::jsonb),
    ('leave_alone_from', '0.5'::jsonb),
    ('skip_rules', '[]'::jsonb),
    ('important_rules', '[]'::jsonb)
ON CONFLICT (name) DO NOTHING;
