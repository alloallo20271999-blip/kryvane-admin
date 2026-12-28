-- Preserve the prior global choice as a fallback; no payment or balance changes.
ALTER TABLE op_payment_provider_config
 ADD COLUMN country_overrides jsonb NOT NULL DEFAULT '{}'::jsonb
 CHECK (jsonb_typeof(country_overrides) = 'object');
