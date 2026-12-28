import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { getGetAdminPaymentProviderQueryKey, getGetSonaraOperatorsQueryKey, useGetAdminPaymentProvider, useUpdateAdminPaymentProvider } from '@workspace/api-client-react';
import { Panel, QErr, Skel, FlashMsg, flashErr, type Flash } from './shared';

export function PaymentProvider() {
  const qc = useQueryClient();
  const query = useGetAdminPaymentProvider({ query: {
    queryKey: getGetAdminPaymentProviderQueryKey(), staleTime: 0, refetchInterval: 15_000,
  } });
  const change = useUpdateAdminPaymentProvider();
  const [flash, setFlash] = useState<Flash>(null);
  const config = query.data;
  const select = (country: string, countryName: string, provider: 'paynora' | 'saspay') => {
    if (!config || change.isPending || !window.confirm(
      `Utiliser ${provider === 'paynora' ? 'Paynora' : 'SasPay'} pour les nouvelles recharges au ${countryName} uniquement ? Les autres pays et les demandes en cours ne changent pas.`,
    )) return;
    setFlash(null);
    change.mutate({ data: { country: country as '+229' | '+228' | '+226' | '+237' | '+225' | '+221', provider, revision: config.revision } }, {
      onSuccess: (saved) => {
        qc.setQueryData(getGetAdminPaymentProviderQueryKey(), saved);
        qc.invalidateQueries({ queryKey: getGetSonaraOperatorsQueryKey() });
        setFlash({ ok: true, t: `Agrégateur enregistré pour ${countryName}. Les autres pays restent inchangés.` });
      },
      onError: (error) => {
        setFlash(flashErr(error));
        qc.invalidateQueries({ queryKey: getGetAdminPaymentProviderQueryKey() });
      },
    });
  };
  return <Panel title="Agrégateur des dépôts par pays">
    {query.isLoading ? <Skel /> : query.error ? <QErr e={query.error} retry={() => query.refetch()} /> : config && <>
      <FlashMsg f={flash} />
      <p>Choisissez l’agrégateur de chaque pays. Le bouton marqué « actif » indique le choix enregistré.</p>
      {config.countries.map((country) => <div key={country.country} data-testid={`admin-provider-country-${country.country}`}
        style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', padding: '14px 0', borderBottom: '1px solid #64748b55' }}>
        <strong>{country.name} <small>({country.currency})</small></strong>
        <div role="group" aria-label={`Agrégateur pour ${country.name}`} style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {(['saspay', 'paynora'] as const).map((provider) => {
          const configured = provider === 'paynora' ? config.paynoraConfigured : config.saspayConfigured;
          const name = provider === 'paynora' ? 'Paynora' : 'SasPay';
          return <button type="button" className="b" key={provider}
            data-testid={`admin-provider-${country.country}-${provider}`}
            aria-pressed={country.provider === provider}
            disabled={change.isPending || !configured || country.provider === provider}
            onClick={() => select(country.country, country.name, provider)}>
            {configured ? `${name}${country.provider === provider ? ' — actif' : ''}` : `${name} : clé non configurée`}
          </button>;
        })}
        </div>
      </div>)}
      <p><strong>Niger</strong> — Paiement manuel uniquement.</p>
      <p>Application immédiate aux nouvelles demandes, sans redémarrage. Les paiements en cours restent sur leur prestataire d’origine. Niger ainsi que Wave (Côte d’Ivoire et Sénégal) restent manuels.</p>
      <p>Une clé configurée ne garantit pas l’activation de tous les réseaux chez le prestataire.</p>
    </>}
  </Panel>;
}
