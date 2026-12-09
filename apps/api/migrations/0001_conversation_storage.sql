CREATE TABLE IF NOT EXISTS aura_conversations (
    id UUID PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS aura_chat_messages (
    id UUID PRIMARY KEY,
    conversation_id UUID NOT NULL REFERENCES aura_conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    locale TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ordinal BIGSERIAL NOT NULL UNIQUE
);

CREATE INDEX IF NOT EXISTS aura_chat_messages_conversation_created_idx
    ON aura_chat_messages (conversation_id, created_at, id);
