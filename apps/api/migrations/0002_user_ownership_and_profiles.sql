-- Per-user conversation ownership and semantic profile storage. Safe to run more than once.
-- Conversations created before this migration keep user_id NULL: they stay readable only while
-- auth is off, and are never shown to a signed-in user.
BEGIN;

ALTER TABLE aura_conversations ADD COLUMN IF NOT EXISTS user_id UUID;

CREATE INDEX IF NOT EXISTS aura_conversations_user_updated_idx
    ON aura_conversations (user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS aura_user_profiles (
    user_id UUID PRIMARY KEY,
    profile JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Only the API reads this table. With row level security on and no policy, Supabase's public
-- REST roles see nothing even if they hold table privileges.
ALTER TABLE aura_user_profiles ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE
    api_role TEXT;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON aura_user_profiles FROM %I', api_role);
        END IF;
    END LOOP;

    -- On Supabase, deleting an account also deletes its conversations and profile.
    IF to_regclass('auth.users') IS NOT NULL THEN
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'aura_conversations_user_fk')
        THEN
            ALTER TABLE aura_conversations ADD CONSTRAINT aura_conversations_user_fk
                FOREIGN KEY (user_id) REFERENCES auth.users (id) ON DELETE CASCADE;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'aura_user_profiles_user_fk')
        THEN
            ALTER TABLE aura_user_profiles ADD CONSTRAINT aura_user_profiles_user_fk
                FOREIGN KEY (user_id) REFERENCES auth.users (id) ON DELETE CASCADE;
        END IF;
    END IF;
END $$;

COMMIT;
