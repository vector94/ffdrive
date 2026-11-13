-- Accounts: who may use the app. Each has a name, a password kept only as its salted scrypt hash, and a role: an
-- admin manages the files and the accounts, a user searches, asks and reads. The first admin is made on the command
-- line (ffdrive add-user NAME --admin); the others in the app, by an admin.
CREATE TABLE users (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name          TEXT UNIQUE NOT NULL,                -- trimmed, at most 64 characters, matched exactly
    password_hash TEXT NOT NULL,                       -- scrypt$16384$8$1$<salt hex>$<hash hex>; never the password
    role          TEXT NOT NULL CHECK (role IN ('admin','user')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- A browser signed in to an account. The browser keeps a random token in a cookie; only the token's SHA-256 is kept
-- here, so what is stored cannot be used to sign in. An expired session counts as none. Removing an account ends its
-- sessions.
CREATE TABLE sessions (
    token_hash CHAR(64) PRIMARY KEY,
    user_id    BIGINT NOT NULL REFERENCES users ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL
);
