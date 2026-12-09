-- Category vocabulary (carried over from the prototype) and system tags owned by the linker.
INSERT INTO tags (tag, kind, label) VALUES
  ('rent','category','Rent'), ('groceries','category','Groceries'), ('dining','category','Dining'),
  ('transport','category','Transport'), ('fuel','category','Fuel'), ('salary','category','Salary'),
  ('income','category','Other income'), ('insurance','category','Insurance'), ('emi','category','EMI / loan'),
  ('utilities','category','Utilities'), ('subscriptions','category','Subscriptions'),
  ('medical','category','Medical'), ('shopping','category','Shopping'), ('travel','category','Travel'),
  ('investment','category','Investment'), ('fees','category','Bank fees and charges'),
  ('cash','category','Cash withdrawal'), ('other','category','Other'),
  ('transfer:self','system','Transfer between own accounts'),
  ('transfer:user','system','Transfer between users'),
  ('on-behalf','system','Paid on someone else''s behalf');
