-- Banks we expect to support first. Adding a bank here does not add a parser; see docs/lld.md §3.
INSERT INTO banks (bank_id, name) VALUES
  ('axis','Axis Bank'), ('hdfc','HDFC Bank'), ('icici','ICICI Bank'),
  ('sbi','State Bank of India'), ('kotak','Kotak Mahindra Bank')
ON CONFLICT(bank_id) DO NOTHING;
