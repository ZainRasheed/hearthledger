-- Questions become numbered items in a batch (one WhatsApp message), and can be about a tag, a
-- proposed transfer link, or an on-behalf candidate (LLD §5.4, §8).
ALTER TABLE questions ADD COLUMN kind TEXT NOT NULL DEFAULT 'tag' CHECK (kind IN ('tag','link','on_behalf'));
ALTER TABLE questions ADD COLUMN item_no INTEGER;
ALTER TABLE questions ADD COLUMN link_id INTEGER REFERENCES transfer_links;
ALTER TABLE questions ADD COLUMN proposal TEXT;   -- JSON: the line shown and what a yes would record
CREATE UNIQUE INDEX questions_batch_item ON questions (batch_id, item_no);
