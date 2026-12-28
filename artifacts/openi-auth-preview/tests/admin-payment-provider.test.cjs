const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const read = file => fs.readFileSync(path.join(__dirname, '..', file), 'utf8');

test('native administration persists an authenticated provider selection with revision protection', () => {
  const source = read('src/admin/PaymentProvider.tsx');
  assert.match(source, /useGetAdminPaymentProvider/);
  assert.match(source, /useUpdateAdminPaymentProvider/);
  assert.match(source, /revision: config.revision/);
  assert.match(source, /country: country as/);
  assert.match(source, /config.countries.map/);
  assert.match(source, /country.provider === provider/);
  assert.match(source, /setQueryData/);
  assert.match(source, /window.confirm/);
  assert.match(read('src/admin/AdminApp.tsx'), /<PaymentProvider \/>/);
  assert.doesNotMatch(source, /SECRET_KEY|API_KEY|type="password"/);
});

test('original administration offers both aggregators instead of the obsolete reserve toggles', () => {
  const source = read('public/imported-admin/admin.js');
  assert.match(source, /\["saspay","paynora"\].map/);
  assert.match(source, /data-payment-country=/);
  assert.match(source, /"PATCH",\{country,provider,revision\}/);
  assert.doesNotMatch(source, /data-payment-saspay|data-payment-sonara/);
  assert.match(source, /Niger et Wave Côte d’Ivoire restent manuels/);
});
