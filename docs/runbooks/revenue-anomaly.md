# Runbook: anomalia de receita

## Alertas

| Alerta | Severidade | Condição (resumo de `prometheus-rules.yaml`) |
|---|---|---|
| `OCSRevenueDrop` | page | Valor tarifado em 30 min abaixo de 50 % da mesma janela uma semana antes, por 15 min |
| `OCSCreditLimitSpike` | ticket | 4012 acima de 10 % das decisões de cota e pelo menos o dobro da semana anterior, por 15 min |
| `OCSOverusageLeakage` | ticket | Uso acima do concedido sem saldo para cobrir acima de 1 % do uso de um serviço, por 15 min |

Estes alertas existem porque o SLO não vê dinheiro: um OCS que responde 2001 com preço zero
está 100 % disponível. E 4012 é resposta "boa" no SLI (`docs/sre/slo-policy.md`, seção 2).

## Impacto

| Alerta | Cliente | Receita |
|---|---|---|
| `OCSRevenueDrop` | Em geral nenhum (cobra-se menos) | Vazamento agora: tarifa zerada, zero-rating aplicado onde não devia, tráfego passando sem OCS (CCFH `CONTINUE`) |
| `OCSCreditLimitSpike` | Assinantes com saldo sendo negados: dados bloqueados, chamadas recusadas, ligações para o atendimento | Perda de uso que seria cobrado; risco regulatório e de imagem |
| `OCSOverusageLeakage` | Nenhum | Uso entregue sem cobrança |

Receita em risco por hora, comparada com a mesma janela da semana anterior (R$):

```promql
(
  sum(rate(ocs_charged_amount_micros_total[30m] offset 1w))
  - sum(rate(ocs_charged_amount_micros_total[30m]))
) * 3600 / 1e6
```

## Primeiros 5 minutos

- [ ] A semana anterior é uma base válida? Feriado, campanha, evento: se a base mudou, silenciar
      com o motivo registrado, **sem** subir o limiar.
- [ ] Decompor: dinheiro caiu com unidades estáveis (preço) ou as unidades caíram também
      (tráfego ou reporte)? Consultas 1 a 3.
- [ ] O OCS está queimando SLO ao mesmo tempo? Com CCFH `CONTINUE`, falha do OCS vira queda
      de receita sem queda de tráfego real (`ocs-slo-burn.md`, `diameter-peer-down.md`).
- [ ] Mudança recente: plano tarifário (`config/tariffs.toml` ou `tariffsOverride` do chart),
      versão (`count by (version) (ocs_build_info)`), mudança no core.
- [ ] Avisar revenue assurance já na abertura de um `OCSRevenueDrop`.

## Diagnóstico

### PromQL

```promql
# 1. dinheiro por serviço e zona, agora contra a semana anterior
sum by (service, zone) (rate(ocs_charged_amount_micros_total[30m]))
/
sum by (service, zone) (rate(ocs_charged_amount_micros_total[30m] offset 1w))

# 2. unidades consumidas, agora contra a semana anterior
sum by (service, unit) (rate(ocs_units_consumed_total[30m]))
/
sum by (service, unit) (rate(ocs_units_consumed_total[30m] offset 1w))

# 3. volume de CCR por tipo, agora contra a semana anterior
sum by (request_type) (rate(ocs_diameter_requests_total{command="CCR"}[30m]))
/
sum by (request_type) (rate(ocs_diameter_requests_total{command="CCR"}[30m] offset 1w))

# 4. preço efetivo (micros por unidade): comparar com o mesmo indicador da semana anterior;
#    o valor absoluto mistura consumo de franquia e de dinheiro
sum by (service) (rate(ocs_charged_amount_micros_total[1h]))
/
sum by (service) (rate(ocs_units_consumed_total[1h]))

# 5. decisões de cota
sum by (outcome) (rate(ocs_quota_outcomes_total[15m]))
namespace_job:ocs_quota_credit_limit_reached:ratio_rate15m

# 6. vazamento por uso acima do concedido
sum by (service) (rate(ocs_overusage_units_total[30m]))
/
sum by (service) (rate(ocs_units_consumed_total[30m]))

# 7. falha de charging concomitante
namespace_job:ocs_ccr_errors:ratio_rate5m
sum(rate(dra_requests_total{result!="routed"}[5m]))
```

Referência de preço do plano de laboratório (1 BRL = 1.000.000 micros): dados `home/peak`
R$ 0,04/MiB = 0,038 micro/byte, `home/offpeak` 0,024; voz `home/peak` R$ 1,49/min = 24.833
micros/s; SMS `home` R$ 0,39 = 390.000 micros por evento.

### `OCSRevenueDrop`: leitura da decomposição

| Dinheiro | Unidades | CCRs | Provável | Próximo passo |
|---|---|---|---|---|
| ↓ | = | = | **Preço**: plano novo com preço errado ou zerado; zero-rating (RG 999) estendido a outro RG; faixa horária deslocada | Diff do plano implantado contra o anterior; faixa horária (abaixo) |
| ↓ só numa zona, outra ↑ | = | = | Mapeamento de PLMN servidora para zona mudou (ex.: tráfego doméstico caindo na zona `world`, que é a padrão) | Zonas e MCC/PLMN do plano; mudança de parceiro de roaming |
| ↓ | ↓ | = | Uso reportado menor (Used-Service-Unit), ou migração para RG com zero-rating | Captura: USU por MSCC; consulta 2 por `service` |
| ↓ | ↓ | ↓ | Tráfego não chega ao OCS: problema no core, ou CCFH `CONTINUE` em vigor por falha nossa | Consulta 7; time de core |
| ↓ | = | ↓ só `UPDATE` | Cliente reportando com menos frequência e mais volume por CCR-U: atraso de receita, não perda | Confirmar com a tendência das próximas horas |

**Faixa horária.** O plano usa `timezone = "America/Sao_Paulo"`, pico de segunda a sexta
das 08:00 às 20:00 locais (11:00 a 23:00 UTC). Se a queda começa e termina nesses
horários redondos, suspeite do fuso do plano ou do relógio. Sem tzdata na imagem, o OCS cai
para UTC-3 fixo (o Brasil não tem horário de verão desde 2019), o que está correto hoje.

### `OCSCreditLimitSpike`: causas

| Causa | Assinatura | Próximo passo |
|---|---|---|
| Canal de recarga fora | 4012 sobe e as recargas somem do ledger (`reason='TOPUP'`) | Plataforma de recarga; consulta de ledger abaixo |
| Saldo preso em reservas órfãs | Pico de 4012 depois de queda de pod ou de falhas no DRA, sumindo em cerca de 10 min | `reservation-leak.md` |
| Franquias vencendo juntas | Pico à meia-noite (buckets com `expires_at` no mesmo instante); consumo migra da franquia para o dinheiro | Calendário comercial, `balance_bucket.expires_at` |
| Preço multiplicado | 4012 sobe e a receita sobe junto (saldo acaba rápido) | Diff do plano; preço efetivo (consulta 4) |
| Prioridade de bucket ou mapeamento de RG | RG 101 consumindo dinheiro em vez do pacote social depois de deploy | `rating_groups` dos buckets e do plano |
| Genuíno | Dia de vencimento de ciclo, mas a regra já exige 2x a semana anterior | Confirmar com produto; silenciar com motivo |

```bash
# 4012 por Rating-Group e quantos assinantes distintos: poucos assinantes = caso isolado; muitos = sistêmico
kubectl -n ocs logs -l app.kubernetes.io/component=ocs --since=30m --tail=-1 --max-log-requests=10 \
  | jq -rR 'fromjson? | select(.event=="credit.limit_reached") | "\(.rating_group) \(.subscriber)"' \
  | sort -u | awk '{print $1}' | uniq -c | sort -rn
```

```sql
-- recargas e débitos por hora nas últimas 6 h (store Oracle)
SELECT TRUNC(created_at, 'HH24') AS hora, reason, COUNT(*) AS linhas, SUM(delta) AS delta
  FROM ledger
 WHERE created_at > SYS_EXTRACT_UTC(SYSTIMESTAMP) - INTERVAL '6' HOUR
   AND reason IN ('TOPUP', 'DEBIT')
 GROUP BY TRUNC(created_at, 'HH24'), reason
 ORDER BY 1, 2
/
```

### `OCSOverusageLeakage`: causas

O OCS só concede o que o saldo cobre, então uso acima do concedido nasce no cliente:

| Causa | Assinatura |
|---|---|
| PCEF ignora Final-Unit-Indication | Sessões que receberam `Final-Unit-Action` continuam reportando uso depois |
| Cota grande demais para a velocidade | Concessão de 10 MiB com limiar de 20 %: a 1 Gbit/s, os 2 MiB de folga duram 17 ms. A cota acaba antes de o CCA-U chegar |
| Quota-holding-time ou Validity-Time longos demais | Uso reportado muito depois de esgotada a cota |

O contrato de logs não tem evento de overusage; a prova está na captura, comparando a cota
concedida com o uso reportado na mesma sessão:

```bash
scripts/diameter-capture.sh -i any -p 3868 -d 120 -o /tmp/cap
ocs-pcap "$(ls -t /tmp/cap/*.pcap* | head -1)" --top 5
```

Filtros de Wireshark: `diameter.cmd.code == 272 && diameter.Final-Unit-Action`,
`diameter.Session-Id == "<id>"` e, dentro da sessão, os `diameter.CC-Total-Octets` de
Granted-Service-Unit contra Used-Service-Unit.

### Conciliação

Coleta dos arquivos dos três pods e, no store `oracle`, exportação do ledger:
`README.md`, seção "Conciliação com `ocs-ra`".

```bash
ocs-ra --cdr-dir ra/cdr --ledger-dir ra/ledger --json > ra.json; echo "saida=$?"
jq '{mismatch_count, cdr_only_count, ledger_only_count, cdr_total_micros, ledger_total_micros}' ra.json
```

Saída 1 significa `mismatch` ou `cdr_only`: CDR e ledger discordam ("registrou errado").
Saída 0 com a receita caindo significa que os dois lados concordam, e o problema está antes,
no preço, na cota ou no cliente ("cobrou errado"), que é o que a decomposição acima isola.
Exemplo: zero-rating aplicado por engano num serviço pago gera CDR com `charged_micros` 0 e
nenhum débito, que o `ocs-ra` conta como conciliado; só a consulta por serviço mostra.

## Mitigação (do menor para o maior risco)

| # | Ação | Quando | Custo e risco |
|---|---|---|---|
| 1 | Silenciar com motivo registrado | Base da semana anterior inválida (feriado, campanha) | Nenhum, se o motivo for verdadeiro; revisar na revisão semanal de alertas |
| 2 | Acionar o time de core (CCFH, Final-Unit-Indication, quota-holding-time) | Causa no cliente | Nenhum do nosso lado |
| 3 | Reverter o plano tarifário pelo pipeline | Preço, zona, faixa ou zero-rating errados após mudança | Mudança de classe normal (dupla aprovação, uma de negócio). Reinicia os pods: perde sessões em memória. Ainda assim, vazamento contínuo costuma custar mais que as sessões |
| 4 | Reduzir `default_grant` ou `max_grant` do serviço | Overusage por cota grande demais | Mais CCR-U e mais carga; revisar capacidade antes (`ocs-high-latency.md`) |
| 5 | Correção de saldo dos assinantes afetados | 4012 indevido ou cobrança a maior | Decisão de revenue assurance e produto; sempre por lançamento com ledger (`REFUND`/`TOPUP`), nunca `UPDATE` direto em `balance_bucket` |

## Escalonamento

| Situação | Quem |
|---|---|
| `OCSRevenueDrop` confirmado | IC, revenue assurance, dono de produto/preço |
| Mudança tarifária envolvida | Quem aprovou a mudança (aprovador de negócio) e time de charging |
| Causa no PCEF/SMF | Time de core de pacotes |
| Recarga fora | Dono da plataforma de recarga |
| Assinantes negados indevidamente em volume | Atendimento ao cliente, para script de resposta |

## Verificação da recuperação

- [ ] Consulta 1 de volta perto de 1,0 (ou da razão esperada para o dia) por 1 h.
- [ ] `namespace_job:ocs_quota_credit_limit_reached:ratio_rate15m` na faixa da semana
      anterior.
- [ ] Overusage abaixo de 1 % do uso em todos os serviços.
- [ ] Receita perdida estimada (R$) e janela UTC registradas no incidente para revenue
      assurance.
- [ ] `ocs-ra` do período executado: `mismatch_count` e `cdr_only_count` zerados ou
      explicados, e `ledger_only_count` compatível com as sessões ainda abertas.
