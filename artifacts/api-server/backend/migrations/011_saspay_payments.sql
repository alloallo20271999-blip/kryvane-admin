-- Additive only: legacy rows keep their original provider, identity and credit.
ALTER TABLE op_payment_requests ADD COLUMN IF NOT EXISTS provider text NOT NULL DEFAULT 'sonarapay';
ALTER TABLE op_payment_requests ADD COLUMN IF NOT EXISTS provider_payment_id text;
ALTER TABLE op_payment_requests ADD COLUMN IF NOT EXISTS checkout_url text;
ALTER TABLE op_payment_requests ADD COLUMN IF NOT EXISTS instructions text;
ALTER TABLE op_payment_requests ADD COLUMN IF NOT EXISTS request_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE op_payment_requests ADD CONSTRAINT op_payment_provider_check CHECK(provider IN ('sonarapay','saspay'));
CREATE UNIQUE INDEX IF NOT EXISTS op_payment_provider_identity
 ON op_payment_requests(provider,provider_payment_id) WHERE provider_payment_id IS NOT NULL;
