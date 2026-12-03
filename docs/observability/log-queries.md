# Consultas de logs e métricas

Consultas prontas para as investigações mais comuns no OCS e no DRA, nas ferramentas que
o pipeline de `deploy/observability` alimenta: Kibana (KQL e ES|QL), Splunk (SPL),
Grafana Loki (LogQL) e Dynatrace (DQL). No fim, um guia rápido de PromQL com as métricas
do contrato.

Convenções usadas nos exemplos:

| Backend | Onde estão os logs | Observação |
|---|---|---|
| Elasticsearch | data stream `logs-ocs-*` | campos da aplicação na raiz; `@timestamp` = `ts`; metadados em `kubernetes.*` |
| Splunk | `index=ocs sourcetype="ocs:json"` | `KV_MODE = json` no sourcetype |
| Loki | `{namespace="ocs"}` | labels de stream só `namespace`, `pod`, `container`; o resto vem de `\| json` |
| Dynatrace | `fetch logs` filtrando `k8s.namespace.name == "ocs"` | JSON em `content`, extraído com `parse` |

## Esquema do log

Uma linha JSON por evento em stdout (contrato, seção 8). Exemplo:

```json
{"ts":"2026-11-20T12:00:00.123+00:00","level":"DEBUG","logger":"ocs.gy","msg":"ccr processed",
 "node":"ocs-0","event":"ccr.processed","session_id":"pgw1.ocs.lab;1732104000;42",
 "subscriber":"5511*******0042","request_type":"UPDATE","request_number":3,
 "result_code":2001,"duration_ms":4.2,"peer":"dra-0.ocs.lab"}
```

| Campo | Tipo | Presença | Descrição |
|---|---|---|---|
| `ts` | string RFC 3339, UTC, ms | sempre | instante do evento (vira `@timestamp`/`_time`) |
| `level` | string | sempre | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `logger` | string | sempre | módulo emissor (`ocs.gy`, `ocs.dra`, ...) |
| `msg` | string | sempre | texto livre; **não** use em alertas, pode mudar |
| `node` | string | sempre | Origin-Host/pod que emitiu |
| `event` | string | quase sempre | nome estável: `ccr.processed` (DEBUG quando o Result-Code é 2001, INFO nos demais: no nível padrão INFO só aparecem as respostas diferentes de 2001), `ccr.failed` (ERROR: exceção ao processar o CCR, respondida 5012 e contada no SLI), `credit.limit_reached`, `peer.connected`, `peer.disconnected`, `reservation.expired` (agregado por varredura: campo `count`, sem `session_id`), `dra.failover`, `dra.started`, `node.started`, `node.crashed`, `shutdown.drain`, `demo.started` (só no console demo). Não há evento por CDR gravado. As linhas de erro `request handler failed` e `housekeeping failed` saem sem `event` |
| `session_id` | string | contexto | Session-Id Diameter (RFC 6733 8.8) |
| `subscriber` | string | contexto | MSISDN **mascarado** |
| `request_type` | string | contexto | `INITIAL`, `UPDATE`, `TERMINATION`, `EVENT` |
| `request_number` | inteiro | contexto | CC-Request-Number |
| `result_code` | inteiro | contexto | Result-Code da resposta |
| `duration_ms` | número | contexto | tempo de processamento da requisição |
| `peer` | string | contexto | Origin-Host do peer Diameter |
| `rating_group` | inteiro | contexto | Rating-Group do MSCC (`credit.limit_reached`) |
| `from` / `to` | string | `dra.failover` | OCS cuja conexão caiu com o pedido em voo / OCS que recebeu o reenvio com bit T |
| `count` | inteiro | `reservation.expired` | reservas devolvidas na varredura |
| `exc` | string | erros | traceback (`ccr.failed`, `request handler failed`) |

**LGPD.** `subscriber` sai mascarado da aplicação (`5511*******0042`) e o Fluent Bit
mascara de novo qualquer valor só com dígitos. MSISDN, IMSI e IP do UE nunca aparecem
em claro em log, métrica ou label. Para investigar a reclamação de um assinante, obtenha
o `session_id` pelo sistema de origem (CDR/billing, com acesso auditado) e consulte os
logs por sessão; não existe, nem deve existir, busca por número completo nos logs.
Mapeie `result_code`, `request_number`, `rating_group` como numéricos e os demais como
`keyword` para as consultas por faixa abaixo funcionarem.

## Investigações

### 1. CCRs com falha que consomem o SLO (3xxx, 5012, 5031)

Kibana (KQL):

```
event : "ccr.processed" and ((result_code >= 3000 and result_code < 4000) or result_code : (5012 or 5031))
```

ES|QL:

```
FROM logs-ocs-*
| WHERE @timestamp >= NOW() - 15 minutes AND event == "ccr.processed"
| WHERE (result_code >= 3000 AND result_code < 4000) OR result_code IN (5012, 5031)
| STATS failures = COUNT(*) BY node, result_code, request_type
| SORT failures DESC
| LIMIT 20
```

Splunk:

```
index=ocs sourcetype="ocs:json" event="ccr.processed" earliest=-15m
| where (result_code>=3000 AND result_code<4000) OR result_code=5012 OR result_code=5031
| stats count AS failures BY node, result_code, request_type
| sort - failures
```

Loki:

```
sum by (node, result_code, request_type) (
  count_over_time(
    {namespace="ocs"} |= "ccr.processed" | json
      | event="ccr.processed"
      | (result_code >= 3000 and result_code < 4000) or result_code = 5012 or result_code = 5031
    [15m]
  )
)
```

Dynatrace:

```
fetch logs, from: now() - 15m
| filter k8s.namespace.name == "ocs"
| parse content, "JSON:j"
| fieldsAdd event = j[event], node = j[node], request_type = j[request_type], result_code = toLong(j[result_code])
| filter event == "ccr.processed"
| filter (result_code >= 3000 and result_code < 4000) or result_code == 5012 or result_code == 5031
| summarize failures = count(), by: {node, result_code, request_type}
| sort failures desc
```

Leitura: concentrado em um `node`, drene o pod; espalhado, procure a dependência comum
(store, DRA, rede). `5031` sobe junto com deploy de tarifa; `3004` (too busy) indica
sobrecarga.

### 2. Linha do tempo de uma sessão (DRA + OCS)

Kibana (KQL), ordenando por `@timestamp`:

```
session_id : "pgw1.ocs.lab;1732104000;42"
```

ES|QL:

```
FROM logs-ocs-*
| WHERE session_id == "pgw1.ocs.lab;1732104000;42"
| KEEP @timestamp, kubernetes.pod_name, event, request_type, request_number, result_code, duration_ms, node, peer
| SORT @timestamp ASC
```

Splunk:

```
index=ocs sourcetype="ocs:json" session_id="pgw1.ocs.lab;1732104000;42"
| sort 0 _time
| table _time, kubernetes.pod_name, event, request_type, request_number, result_code, duration_ms, node, peer
```

Loki (filtro de linha antes do `json`: corta o volume antes de parsear):

```
{namespace="ocs"} |= "pgw1.ocs.lab;1732104000;42" | json
  | session_id="pgw1.ocs.lab;1732104000;42"
  | line_format "{{.ts}} {{.node}} {{.event}} {{.request_type}}#{{.request_number}} rc={{.result_code}} {{.duration_ms}}ms"
```

Dynatrace:

```
fetch logs, from: now() - 24h
| filter k8s.namespace.name == "ocs" and contains(content, "pgw1.ocs.lab;1732104000;42")
| parse content, "JSON:j"
| filter j[session_id] == "pgw1.ocs.lab;1732104000;42"
| fields timestamp, k8s.pod.name, event = j[event], request_type = j[request_type],
         request_number = j[request_number], result_code = j[result_code], node = j[node]
| sort timestamp asc
```

O que procurar: `request_number` pulando (mensagem perdida), a mesma CCR em dois `node`
(failover do DRA, com a linha `dra.failover` da sessão mostrando `from` e `to`; o OCS deve
responder a duplicata sem cobrar de novo). Reserva vencida antes do CCR-T (cliente não
voltou dentro do Validity-Time) não aparece aqui, porque `reservation.expired` é agregado e
não tem `session_id`: procure a sessão no ledger, `reason` `EXPIRY`.

### 3. CCRs lentas (acima de 50 ms)

Kibana (KQL):

```
event : "ccr.processed" and duration_ms > 50
```

ES|QL:

```
FROM logs-ocs-*
| WHERE @timestamp >= NOW() - 1 hour AND event == "ccr.processed"
| STATS p50 = PERCENTILE(duration_ms, 50), p99 = PERCENTILE(duration_ms, 99),
        slow = COUNT(CASE(duration_ms > 50, 1, null)), total = COUNT(*) BY request_type, node
| EVAL slow_pct = ROUND(100.0 * slow / total, 2)
| SORT p99 DESC
```

Splunk:

```
index=ocs sourcetype="ocs:json" event="ccr.processed" earliest=-1h
| stats perc50(duration_ms) AS p50, perc99(duration_ms) AS p99,
        count(eval(duration_ms>50)) AS slow, count AS total BY request_type, node
| eval slow_pct=round(100*slow/total, 2)
| sort - p99
```

Loki:

```
quantile_over_time(0.99,
  {namespace="ocs"} |= "ccr.processed" | json | event="ccr.processed"
    | unwrap duration_ms | __error__=""
  [5m]
) by (request_type)
```

Dynatrace:

```
fetch logs, from: now() - 1h
| filter k8s.namespace.name == "ocs"
| parse content, "JSON:j"
| fieldsAdd event = j[event], request_type = j[request_type], duration_ms = toDouble(j[duration_ms])
| filter event == "ccr.processed"
| summarize p50 = percentile(duration_ms, 50), p99 = percentile(duration_ms, 99),
            slow = countIf(duration_ms > 50), total = count(), by: {request_type}
| fieldsAdd slow_pct = 100.0 * slow / total
| sort p99 desc
```

O histograma do Prometheus é a fonte do SLI; os logs servem para achar *quais* sessões e
nós estão lentos. INITIAL e TERMINATION lentos com UPDATE normal apontam para o store
(reserva e commit).

### 4. Peers Diameter instáveis (flapping)

Kibana (KQL):

```
event : ("peer.connected" or "peer.disconnected")
```

ES|QL:

```
FROM logs-ocs-*
| WHERE @timestamp >= NOW() - 1 hour AND event IN ("peer.connected", "peer.disconnected")
| STATS transitions = COUNT(*) BY peer, node, event
| SORT transitions DESC
```

Splunk:

```
index=ocs sourcetype="ocs:json" (event="peer.connected" OR event="peer.disconnected") earliest=-1h
| timechart span=5m count BY peer
```

Loki:

```
sum by (peer, event) (
  count_over_time({namespace="ocs"} |= "peer." | json | event=~`peer\.(connected|disconnected)` [1h])
)
```

Dynatrace:

```
fetch logs, from: now() - 1h
| filter k8s.namespace.name == "ocs"
| parse content, "JSON:j"
| fieldsAdd event = j[event], peer = j[peer]
| filter in(event, array("peer.connected", "peer.disconnected"))
| makeTimeseries transitions = count(), by: {peer}, interval: 5m
```

Desconexões periódicas no mesmo intervalo costumam ser timeout de NAT/firewall stateful
derrubando a conexão ociosa (o watchdog Tw precisa ser menor que o timeout do
equipamento) ou o DWR sem resposta (RFC 3539). Rode `scripts/net-triage.sh` contra o peer.

### 5. Failovers do DRA por OCS de origem

`dra.failover` traz `from` (o OCS cuja conexão caiu com o pedido em voo) e `to` (quem
recebeu o reenvio com bit T). Os exemplos agrupam por `from`, renomeado para `failed_ocs`
porque `from` é palavra reservada em ES|QL e DQL.

Kibana (KQL):

```
event : "dra.failover"
```

ES|QL:

```
FROM logs-ocs-*
| WHERE @timestamp >= NOW() - 1 hour AND event == "dra.failover"
| EVAL failed_ocs = `from`
| STATS failovers = COUNT(*) BY failed_ocs, bucket = BUCKET(@timestamp, 5 minutes)
| SORT bucket ASC
```

Splunk:

```
index=ocs sourcetype="ocs:json" event="dra.failover" earliest=-1h
| rename "from" AS failed_ocs
| timechart span=5m count BY failed_ocs
```

Loki:

```
sum by (failed_ocs) (
  count_over_time({namespace="ocs"} |= "dra.failover" | json event="event", failed_ocs="from"
    | event="dra.failover" [5m])
)
```

Dynatrace:

```
fetch logs, from: now() - 1h
| filter k8s.namespace.name == "ocs"
| parse content, "JSON:j"
| filter j[event] == "dra.failover"
| fieldsAdd failed_ocs = j[`from`]
| makeTimeseries failovers = count(), by: {failed_ocs}, interval: 5m
```

O DRA só faz failover quando a conexão com o OCS cai com o pedido em voo (restart, DPR,
watchdog sem DWA, rede); timeout nunca gera failover, porque o primeiro OCS pode já ter
cobrado. Failovers concentrados num `from` apontam para esse OCS: cruze com
`peer.disconnected` (campo `reason`) e com `node.crashed`/`shutdown.drain` do mesmo nó.
Timeouts aparecem em `dra_requests_total{result="timeout"}`, não aqui.

### 6. Crédito esgotado (4012) por rating group

Kibana (KQL):

```
event : "credit.limit_reached"
```

ES|QL:

```
FROM logs-ocs-*
| WHERE @timestamp >= NOW() - 1 hour AND event == "credit.limit_reached"
| STATS n = COUNT(*), sessions = COUNT_DISTINCT(session_id) BY rating_group, node
| SORT n DESC
```

Splunk:

```
index=ocs sourcetype="ocs:json" event="credit.limit_reached" earliest=-1h
| timechart span=5m count BY rating_group
```

Loki:

```
sum by (rating_group) (
  count_over_time({namespace="ocs"} |= "credit.limit_reached" | json | event="credit.limit_reached" [5m])
)
```

Dynatrace:

```
fetch logs, from: now() - 1h
| filter k8s.namespace.name == "ocs"
| parse content, "JSON:j"
| filter j[event] == "credit.limit_reached"
| fieldsAdd rating_group = toLong(j[rating_group])
| summarize n = count(), by: {rating_group}
| sort n desc
```

Pico em um único rating group logo após deploy de tarifa sugere erro de mapeamento
(por exemplo RG 101 sem consumir o pacote social, ou RG 999 perdendo o zero-rating).

### 7. Pipeline de CDR e reservas expiradas

Reservas que venceram sem CCR-T, nos logs; CDRs gravados, na métrica. Não existe evento de
log por CDR (seria uma linha por sessão): a prova de gravação é
`ocs_cdr_records_total{cause}` e o arquivo `var/cdr/cdr-<nó>-AAAAMMDDHH.jsonl`.

Cada linha `reservation.expired` é uma varredura que expirou reservas; quantas, está no
campo `count` (e em `ocs_reservations_expired_total`).

ES|QL:

```
FROM logs-ocs-*
| WHERE @timestamp >= NOW() - 1 hour AND event == "reservation.expired"
| STATS n = COUNT(*) BY node, minute = BUCKET(@timestamp, 1 minute)
| SORT minute ASC
```

Kibana (KQL): `event : "reservation.expired"`, visualizado no Lens por `node`.

Splunk:

```
index=ocs sourcetype="ocs:json" event="reservation.expired" earliest=-1h
| timechart span=1m count BY node
```

Loki:

```
sum by (node) (
  count_over_time({namespace="ocs"} |= "reservation.expired" | json | event="reservation.expired" [1m])
)
```

Dynatrace:

```
fetch logs, from: now() - 1h
| filter k8s.namespace.name == "ocs"
| parse content, "JSON:j"
| fieldsAdd event = j[event], node = j[node]
| filter event == "reservation.expired"
| makeTimeseries n = count(), by: {node}, interval: 1m
```

CDRs por pod por minuto (lacuna = pipeline parado) e minutos desde o último CDR, em PromQL
(o "último CDR por nó" vem daqui, não do log):

```promql
# CDRs gravados por pod, por minuto
sum by (instance) (increase(ocs_cdr_records_total[1m]))

# minutos desde o último CDR, por pod (olha até 1 h para trás; pod sem CDR na última hora
# some do resultado: confira com a consulta acima)
(
  time()
  -
  max by (instance) (max_over_time((timestamp(changes(ocs_cdr_records_total[1m]) > 0))[1h:1m]))
) / 60
```

### 8. Erros da aplicação e drenagem em deploy

ES|QL:

```
FROM logs-ocs-*
| WHERE @timestamp >= NOW() - 30 minutes AND (level == "ERROR" OR event == "shutdown.drain")
| STATS n = COUNT(*) BY level, logger, event, node
| SORT n DESC
```

Splunk:

```
index=ocs sourcetype="ocs:json" (level="ERROR" OR event="shutdown.drain") earliest=-30m
| stats count BY level, logger, event, node
| sort - count
```

Loki:

```
sum by (logger, event) (count_over_time({namespace="ocs"} | json | level="ERROR" [15m]))
```

Dynatrace:

```
fetch logs, from: now() - 30m
| filter k8s.namespace.name == "ocs"
| parse content, "JSON:j"
| fieldsAdd level = j[level], logger = j[logger], event = j[event]
| filter level == "ERROR" or event == "shutdown.drain"
| summarize n = count(), by: {level, logger, event}
| sort n desc
```

`shutdown.drain` seguido de erros em CCR indica drenagem curta demais para o tráfego em
voo (`OCS_DRAIN_SECONDS` menor que o tempo que o DRA leva para tirar o peer).

## Guia rápido de PromQL

Métricas do contrato (seção 3) e recording rules de
`deploy/helm/ocs/files/prometheus-rules.yaml`.

| Pergunta | Consulta |
|---|---|
| CCR/s por tipo | `sum by (request_type) (rate(ocs_diameter_requests_total{command="CCR"}[5m]))` |
| p99 da CCR por tipo | `histogram_quantile(0.99, sum by (le, request_type) (rate(ocs_diameter_request_duration_seconds_bucket{command="CCR"}[5m])))` |
| p99 por pod (achar o pod ruim) | `namespace_job_instance:ocs_ccr_duration_seconds:p99_rate5m` |
| Top 5 result codes | `topk(5, sum by (result_code) (rate(ocs_diameter_requests_total{command="CCR"}[5m])))` |
| SLI de disponibilidade (1 h) | `1 - namespace_job:ocs_ccr_errors:ratio_rate1h` |
| SLI de latência exato (CCR <= 50 ms) | `sum(rate(ocs_diameter_request_duration_seconds_bucket{command="CCR",le="0.05"}[5m])) / sum(rate(ocs_diameter_request_duration_seconds_count{command="CCR"}[5m]))` |
| Burn rate de disponibilidade (1 h) | `namespace_job:ocs_ccr_errors:ratio_rate1h / 0.0005` |
| Burn rate de latência (6 h) | `namespace_job:ocs_ccr_latency_slow:ratio_rate6h / 0.01` |
| Error budget restante (30 d) | `namespace_job:ocs_slo_availability:error_budget_remaining` |
| Receita por minuto por serviço (BRL) | `sum by (service) (rate(ocs_charged_amount_micros_total[5m])) * 60 / 1e6` |
| Receita agora vs. semana passada | `sum(rate(ocs_charged_amount_micros_total[30m])) / sum(rate(ocs_charged_amount_micros_total[30m] offset 1w))` |
| Participação de 4012 nas decisões de cota | `namespace_job:ocs_quota_credit_limit_reached:ratio_rate15m` |
| Vazamento por uso acima da cota | `sum by (service) (rate(ocs_overusage_units_total[30m])) / sum by (service) (rate(ocs_units_consumed_total[30m]))` |
| Reservas por sessão (vazamento sobe a razão) | `sum(ocs_active_reservations) / sum(ocs_active_sessions)` |
| Duplicatas (retransmissão após failover) | `sum(rate(ocs_duplicate_requests_total[5m]))` |
| Upstreams fora no DRA | `dra_upstream_up == 0` |
| Failovers na última hora | `sum(increase(dra_failovers_total[1h]))` |
| Timeouts do DRA por upstream | `sum by (upstream) (rate(dra_requests_total{result="timeout"}[5m]))` |
| Peers Diameter por pod OCS | `ocs_diameter_peers_connected` |
| Versões em execução | `count by (version, store) (ocs_build_info)` |
| Nchf com erro 5xx | `sum by (operation) (rate(ocs_nchf_requests_total{status=~"5.."}[5m]))` |
| Séries por métrica (cardinalidade) | `topk(10, count by (__name__) ({__name__=~"ocs_.*\|dra_.*"}))` |

Cuidados:

- `rate()` sempre antes de `sum()`, nunca o contrário: o `rate` trata reinício de contador
  por série; somar antes esconde o reset e gera picos falsos.
- `histogram_quantile` agrega por `le` (e pelos labels que quiser manter); sem `le` no
  `by`, o resultado é `NaN`.
- Divisões com denominador possivelmente zero: filtre com `> 0`
  (`... / (sum(rate(x[5m])) > 0)`) para obter "sem dado" em vez de `NaN`/`+Inf`.
- Em dashboards prefira `$__rate_interval` a janelas fixas: ele respeita o intervalo de
  scrape configurado no datasource (`timeInterval: 15s`).
