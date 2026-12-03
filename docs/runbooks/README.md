# Runbooks

Um runbook por alerta de `deploy/helm/ocs/files/prometheus-rules.yaml` (o link está na
anotação `runbook_url` de cada regra), mais a árvore de diagnóstico de rede. Cada runbook
segue a mesma ordem: alertas, impacto em cliente e receita, primeiros 5 minutos,
diagnóstico, mitigação ordenada por risco, escalonamento e verificação.

## Índice

| Runbook | Alertas | Severidade |
|---|---|---|
| [ocs-slo-burn.md](ocs-slo-burn.md) | `OCSAvailabilityBudgetBurnFast`, `OCSAvailabilityBudgetBurnSlow`, `OCSNotReady` | page, ticket, ticket |
| [ocs-high-latency.md](ocs-high-latency.md) | `OCSLatencyBudgetBurnFast`, `OCSLatencyBudgetBurnSlow`, `OCSHighLatencyP99` | page, ticket, ticket |
| [diameter-peer-down.md](diameter-peer-down.md) | `DRAEdgeAvailabilityBurnFast`, `OCSDiameterPeersMissing`, `DRANoUpstreamAvailable`, `DRAUpstreamDown` | page, page, page, ticket |
| [reservation-leak.md](reservation-leak.md) | `OCSReservationExpirySpike` | ticket |
| [cdr-pipeline-stalled.md](cdr-pipeline-stalled.md) | `OCSCDRPipelineStalled` | page |
| [revenue-anomaly.md](revenue-anomaly.md) | `OCSRevenueDrop`, `OCSCreditLimitSpike`, `OCSOverusageLeakage` | page, ticket, ticket |
| [network-triage.md](network-triage.md) | Sem alerta próprio: árvore L3/L4/L7 usada pelos runbooks acima | |
| [oracle-performance.md](oracle-performance.md) | Sem alerta próprio: diagnóstico do store Oracle | |

## Convenções usadas em todos os runbooks

| Item | Valor |
|---|---|
| Namespace | `ocs` |
| OCS | StatefulSet `ocs`, pods `ocs-0`, `ocs-1`, `ocs-2`, label `app.kubernetes.io/component=ocs` |
| DRA | Deployment `ocs-dra`, label `app.kubernetes.io/component=dra` |
| Identidade Diameter do OCS | `ocs-N.ocs.lab` (é o valor do label `upstream` em `dra_upstream_up`) |
| Descoberta do DRA | `ocs-headless.ocs.svc.cluster.local:3868`; DNS por pod: `ocs-N.ocs-headless.ocs.svc.cluster.local` |
| Prometheus | Variável `PROM`. No compose: `http://127.0.0.1:9090`. No Kubernetes: o Prometheus que carrega o `PrometheusRule` do chart, via `kubectl port-forward` |
| Horários | UTC em tudo (logs, CDR, Oracle, postmortem) |

Antes de qualquer incidente, a coleta de contexto em um comando:

```bash
scripts/k8s-triage.sh ocs
```

### Logs

Logs são JSON por linha (`interfaces.md`, seção 8). Dois cuidados que custam minutos em
incidente: `kubectl logs -l` usa `--tail=10` por padrão quando há seletor, então passe
`--tail=-1`; e use `jq -R 'fromjson?'` para não abortar numa linha que não seja JSON.

```bash
# todos os pods do OCS, últimos 15 min, só um evento
kubectl -n ocs logs -l app.kubernetes.io/component=ocs --since=15m --tail=-1 --max-log-requests=10 \
  | jq -cR 'fromjson? | select(.event=="ccr.processed")'

# no compose
docker compose logs --no-log-prefix --since 15m ocs-1 ocs-2 | jq -cR 'fromjson? | select(.event=="peer.disconnected")'
```

Consultas equivalentes para o backend central de logs: `docs/observability/log-queries.md`.

O que os logs trazem e o que não trazem, para não procurar o que não existe:

| Evento | Campos úteis | Limite |
|---|---|---|
| `ccr.processed` | `session_id`, `subscriber`, `request_type`, `request_number`, `result_code`, `duration_ms`, `peer` | Com `OCS_LOG_LEVEL=INFO`, só respostas diferentes de 2001 aparecem (2001 é DEBUG). CCR lento com sucesso só se vê na captura (`ocs-pcap --slow-ms 50`). Não traz `rating_group` |
| `ccr.failed` | `session_id`, `request_type`, `exc` (traceback) | ERROR. Exceção ao processar o CCR (store fora, disco cheio, tentativas esgotadas): respondido 5012 e **contado** em `ocs_diameter_requests_total` (`docs/sre/slo-policy.md`, seção 2.4, limitação 6). O mesmo CCR gera também um `ccr.processed` com `result_code` 5012. Não traz `subscriber` |
| `credit.limit_reached` | `session_id`, `subscriber`, `rating_group` | |
| `reservation.expired` | `count` | Agregado por varredura: sem `session_id`. O detalhe por sessão está no ledger (`reason` `EXPIRY`) |
| `peer.connected` / `peer.disconnected` | `peer`, `addr` (conexão), `reason` (desconexão) | |
| `dra.failover` | `from`, `to`, `session_id` | |
| `node.started` | `origin_host`, `diameter`, `nchf`, `admin`, `store` | Nó OCS pronto para tráfego |
| `dra.started` | `listen`, `upstreams`, `dns` | DRA pronto para tráfego |
| `node.crashed` | `sessions_lost` | WARNING. Só no console demo (nó derrubado pelo caos); um pod que morre de verdade não chega a registrar nada |
| `shutdown.drain` | `peers` | |
| `demo.started`, `demo.*` | | Só no console demo (`ocs-demo`) |
| (sem `event`) `msg="request handler failed"` | `peer`, `command`, `exc` (traceback) | Último recurso do peer Diameter para exceção fora do processamento do CCR (ex.: defeito no tratamento de outro comando): respondeu 5012 e a requisição **não** entrou em `ocs_diameter_requests_total` (`docs/sre/slo-policy.md`, seção 2.4, limitação 6). Falha de store ou de disco no CCR aparece como `ccr.failed`, não aqui |
| (sem `event`) `msg="housekeeping failed"` | `exc` | Varredura de reservas e de sessões inativas abortada naquele ciclo |

Não existe evento por CDR gravado (seria uma linha por sessão): a prova de que CDR está
sendo gravado é `ocs_cdr_records_total` e o arquivo crescendo.

Para o detalhe por sessão, o ledger em JSON Lines (`/app/var/ledger/ledger-<nó>-AAAAMMDDHH.jsonl`,
um arquivo por hora UTC) tem `session_id`, `rating_group`, `bucket_kind`, `delta` e `reason`;
os CDRs ficam em `/app/var/cdr/cdr-<nó>-AAAAMMDDHH.jsonl`. No store Oracle, as tabelas
`ledger` e `reservation` são a fonte.

O campo `subscriber` vem mascarado (`5511*******0042`) por LGPD. Para chegar ao assinante
completo, use o `session_id` no Oracle ou no CDR, com o acesso registrado no incidente.

### Exec nos pods

A imagem roda como `10001:10001` com sistema de arquivos somente leitura (gravável só
`/app/var` e `/tmp`). As ferramentas do projeto (`ocs-netprobe`, `ocs-pcap`, `ocs-ra`) e o
Python estão na imagem, então dá para diagnosticar de dentro do próprio pod do DRA ou do OCS
sem instalar nada.

### Conciliação com `ocs-ra`

O `ocs-ra` lê dois diretórios de JSON Lines e concilia dinheiro por (`session_id`,
`rating_group`): CDR (`charged_micros`) contra ledger (`delta` das linhas `DEBIT` e `REFUND`
com `bucket_kind` `MONETARY`). Ele lê só os `*.jsonl` do primeiro nível de cada diretório, e
cada pod grava os próprios arquivos: junte os três antes.

```bash
mkdir -p ra/cdr ra/ledger
for p in ocs-0 ocs-1 ocs-2; do
  for d in cdr ledger; do
    kubectl -n ocs exec "$p" -- sh -c "cat /app/var/$d/*.jsonl 2>/dev/null" > "ra/$d/$p.jsonl"
  done
done
```

No store `oracle` o ledger não vai para arquivo (os `ra/ledger/ocs-N.jsonl` saem vazios): ele
está na tabela `ledger`, que não tem `bucket_kind`. Exporte com o tipo do bucket, a partir do
`opened_at` mais antigo dos CDRs; débito de sessão aberta antes do início da exportação
viraria `cdr_only` falso.

```bash
jq -rs 'map(.opened_at) | min | .[0:19] | sub("T"; " ")' ra/cdr/*.jsonl   # início, UTC
```

```sql
DEFINE inicio = '<saída do jq acima>'
SET HEADING OFF FEEDBACK OFF PAGESIZE 0 LINESIZE 4000 TRIMSPOOL ON
SPOOL ra/ledger/ledger-oracle.jsonl
SELECT JSON_OBJECT('session_id' VALUE l.session_id, 'rating_group' VALUE l.rating_group,
                   'bucket_kind' VALUE b.kind, 'delta' VALUE l.delta, 'reason' VALUE l.reason)
  FROM ledger l
  LEFT JOIN balance_bucket b ON b.subscriber_id = l.subscriber_id AND b.bucket_id = l.bucket_id
 WHERE l.reason IN ('DEBIT', 'REFUND')
   AND l.created_at >= TIMESTAMP '&inicio'
/
SPOOL OFF
```

Débito em bucket que já foi removido sai sem `bucket_kind` e é ignorado pelo `ocs-ra`; se o
`cdr_only_count` vier alto, confira isso antes de acionar alguém.

```bash
ocs-ra --cdr-dir ra/cdr --ledger-dir ra/ledger --json > ra.json; echo "saida=$?"
jq '{mismatch_count, cdr_only_count, ledger_only_count, difference_micros}' ra.json
```

Leitura: saída 1 quando há `mismatch` (valores diferentes) ou `cdr_only` (cobrado sem
débito); ambos são defeito nosso. `ledger_only` (débito sem CDR) não muda o código de saída,
porque também é o estado normal de uma sessão ainda aberta; sessão perdida com o pod e CDR
que não foi gravado aparecem só aí. A conciliação é monetária: consumo de franquia (buckets
`DATA`, `VOICE`, `SMS`) não entra.

## Princípios

1. **Mitigar antes de entender.** Os primeiros 5 minutos são para conter o impacto e
   decidir a severidade; causa-raiz vem depois.
2. **Toda mitigação tem custo em sessões.** Reiniciar ou reverter um `ocs-N` perde as
   sessões em memória daquele pod. Prefira o que não reinicia nada.
3. **Duas visões, sempre.** O SLI do OCS não vê o que morre no DRA
   (`docs/sre/slo-policy.md`, seção 2.4). Olhe `ocs_diameter_requests_total` e
   `dra_requests_total` juntos.
4. **Registro com horário.** Cada comando e cada decisão no canal do incidente, em UTC.
5. **`ocs-ra` sai 0 não quer dizer "nada perdido".** Leia `ledger_only_count` no JSON
   (seção "Conciliação com `ocs-ra`").
6. **SLI limpo não quer dizer OCS saudável.** Exceção no processamento do CCR já é contada
   (5012 com `event=ccr.failed`), mas 5002 depois de perda de pod, 4012 por reserva órfã e o
   último recurso do peer (`request handler failed`) continuam fora do SLI
   (`docs/sre/slo-policy.md`, seção 2.4); com cliente reclamando e gráfico verde, procure
   esses sinais e as linhas ERROR nos logs.
