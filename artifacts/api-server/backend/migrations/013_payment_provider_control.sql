-- Private routing configuration only. No balances or pending payments change.
CREATE TABLE op_payment_provider_config (
 id smallint PRIMARY KEY CHECK (id = 1),
 provider text NOT NULL CHECK (provider IN ('default','paynora','saspay')),
 revision bigint NOT NULL CHECK (revision > 0),
 updated_at timestamptz NOT NULL DEFAULT now()
);
