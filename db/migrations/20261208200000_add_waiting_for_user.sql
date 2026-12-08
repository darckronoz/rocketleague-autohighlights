-- migrate:up
-- A match waits for the user when its render needed someone at the PC (the game lost focus, or Rocket League, BakkesMod
-- or OBS was not ready) and nobody answered the orchestrator's question in time. resume_status is the status it goes
-- back to once the user says it can go on, and error says why it waits.
ALTER TABLE matches DROP CONSTRAINT matches_status_check;
ALTER TABLE matches ADD CONSTRAINT matches_status_check
    CHECK (status IN ('ready', 'downloaded', 'rendered', 'edited', 'uploaded', 'cleaned', 'failed', 'waiting_for_user'));

ALTER TABLE matches ADD COLUMN resume_status TEXT
    CONSTRAINT matches_resume_status_check CHECK (resume_status IN ('ready', 'downloaded', 'rendered', 'edited'));
ALTER TABLE matches ADD CONSTRAINT matches_waiting_for_user_check
    CHECK ((status = 'waiting_for_user') = (resume_status IS NOT NULL));

-- A problem that did not stop the match, such as a thumbnail YouTube refused, so its video went out without it.
ALTER TABLE matches ADD COLUMN warning TEXT;

-- migrate:down
ALTER TABLE matches DROP COLUMN warning;

UPDATE matches SET status = resume_status, resume_status = NULL, error = NULL WHERE status = 'waiting_for_user';
ALTER TABLE matches DROP CONSTRAINT matches_waiting_for_user_check;
ALTER TABLE matches DROP COLUMN resume_status;

ALTER TABLE matches DROP CONSTRAINT matches_status_check;
ALTER TABLE matches ADD CONSTRAINT matches_status_check
    CHECK (status IN ('ready', 'downloaded', 'rendered', 'edited', 'uploaded', 'cleaned', 'failed'));
