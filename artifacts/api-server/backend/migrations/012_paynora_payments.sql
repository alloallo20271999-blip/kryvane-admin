-- Expand the provider allowlist only; do not relabel or resubmit existing rows.
ALTER TABLE op_payment_requests DROP CONSTRAINT IF EXISTS op_payment_provider_check;
ALTER TABLE op_payment_requests ADD CONSTRAINT op_payment_provider_check
 CHECK(provider IN ('sonarapay','saspay','paynora'));
