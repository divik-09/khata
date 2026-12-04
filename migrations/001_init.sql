-- Khata: double-entry ledger schema.
-- All amounts are whole paise (1 rupee = 100 paise) stored as bigint. No floats anywhere.

CREATE TABLE accounts (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name           text        NOT NULL,
    kind           text        NOT NULL DEFAULT 'user' CHECK (kind IN ('user', 'system')),
    balance        bigint      NOT NULL DEFAULT 0,   -- cached: always equals the sum of this account's entries
    allow_negative boolean     NOT NULL DEFAULT false,
    created_at     timestamptz NOT NULL DEFAULT now(),
    -- Last line of defence: even buggy application code cannot overdraw a user account.
    CONSTRAINT balance_not_negative CHECK (allow_negative OR balance >= 0)
);

-- Account 1 is "the outside world" (bank and UPI rails). Deposits come out of it and withdrawals go
-- into it, so money is never created or destroyed inside the ledger: all balances always sum to zero.
INSERT INTO accounts (name, kind, allow_negative) VALUES ('external', 'system', true);

CREATE TABLE transactions (
    id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    kind           text        NOT NULL CHECK (kind IN ('deposit', 'withdrawal', 'transfer', 'refund')),
    amount         bigint      NOT NULL CHECK (amount > 0),
    debit_account  bigint      NOT NULL REFERENCES accounts (id),   -- money leaves this account
    credit_account bigint      NOT NULL REFERENCES accounts (id),   -- money arrives in this account
    refund_of      uuid        REFERENCES transactions (id),
    note           text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    CHECK (debit_account <> credit_account),
    CHECK ((kind = 'refund') = (refund_of IS NOT NULL))
);
CREATE INDEX transactions_refund_of ON transactions (refund_of) WHERE refund_of IS NOT NULL;

-- Every transaction writes exactly two entries: a debit (negative) and a credit (positive).
CREATE TABLE entries (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transaction_id uuid        NOT NULL REFERENCES transactions (id),
    account_id     bigint      NOT NULL REFERENCES accounts (id),
    amount         bigint      NOT NULL CHECK (amount <> 0),
    balance_after  bigint      NOT NULL,   -- the account's balance right after this entry (for statements)
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX entries_account ON entries (account_id, id);
CREATE INDEX entries_transaction ON entries (transaction_id);

-- One row per client request. The stored response is replayed if the same key arrives again.
CREATE TABLE idempotency_keys (
    key         text        PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 255),
    fingerprint text        NOT NULL,   -- hash of the request, to catch a key reused for a different request
    status_code int,
    response    jsonb,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- The ledger is append-only: history is corrected with a new transaction, never by editing.
CREATE FUNCTION forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% rows are immutable; record a correcting transaction instead', TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END $$;
CREATE TRIGGER entries_immutable BEFORE UPDATE OR DELETE ON entries
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER transactions_immutable BEFORE UPDATE OR DELETE ON transactions
    FOR EACH ROW EXECUTE FUNCTION forbid_change();

-- Checked at COMMIT: the entries of every transaction touched must sum to zero.
-- A database transaction that would leave the books unbalanced cannot commit.
CREATE FUNCTION entries_must_balance() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT coalesce(sum(amount), 0) FROM entries WHERE transaction_id = NEW.transaction_id) <> 0 THEN
        RAISE EXCEPTION 'entries of transaction % do not sum to zero', NEW.transaction_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER entries_balanced AFTER INSERT ON entries
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION entries_must_balance();
