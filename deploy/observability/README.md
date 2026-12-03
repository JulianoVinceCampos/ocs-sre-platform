# Observabilidade

Como métricas, logs e alertas do OCS e do DRA se encaixam, e como ligar a mesma
instrumentação a Dynatrace, Elastic, Splunk ou Grafana Cloud sem reescrever nada.

```
              :9300/metrics                      rule_files / PrometheusRule
 ocs-server ─────────────┐                 ┌──────────────────────────────────┐
 ocs-dra    ─────────────┼──► Prometheus ──┤ recording: SLI 5m … 30d, budget  │
                         │        │        │ alerting:  burn rate + operação  │
                         │        │        └──────────────────────────────────┘
                         │        ├──► Alertmanager ──► page   (plantão)
                         │        │                 └─► ticket (fila do time)
                         │        └──► Grafana (ocs-overview, ocs-slo)
 stdout JSON ────────────┴──► Fluent Bit ──► Elasticsearch / Splunk HEC
```

## Fonte única

| Artefato | Arquivo | Consumido por |
|---|---|---|
| Regras (recording + alertas) | `deploy/helm/ocs/files/prometheus-rules.yaml` | `PrometheusRule` do chart; Prometheus do compose |
| Dashboards | `deploy/helm/ocs/files/dashboards/*.json` | ConfigMap `grafana_dashboard: "1"` do chart; provisionamento do compose |
| Scrape do lab | `prometheus/prometheus.yml` | compose |
| Roteamento de alertas | `alertmanager/alertmanager.yml` | compose (no cluster, a config do Alertmanager do time) |
| Datasource e provider do Grafana | `grafana/provisioning/` | compose |
| Pipeline de logs | `logging/fluent-bit.yaml` | DaemonSet do Fluent Bit no cluster |

Nomes de métricas, SLIs, alertas e campos de log vêm de
[`docs/architecture/interfaces.md`](../../docs/architecture/interfaces.md). Mudança de nome
começa lá e vai no mesmo PR para regras, dashboards e runbooks.

## Lab local (compose)

```bash
docker compose up -d --build
docker compose --profile load run --rm loadgen
```

| Serviço | URL |
|---|---|
| Prometheus | http://127.0.0.1:9090 (Status > Rules mostra as regras carregadas) |
| Alertmanager | http://127.0.0.1:9093 |
| Grafana | http://127.0.0.1:3000 (anônimo como Viewer; pasta OCS) |

O Prometheus descobre os alvos por DNS do Docker (`dns_sd_configs`): o `ocs-oracle` só
aparece quando o perfil `oracle` está de pé, sem alvo eternamente `down` disparando
`OCSNotReady`. Os receivers do Alertmanager apontam para `*.invalid` de propósito; troque
pelo webhook real (PagerDuty/Opsgenie/Teams/Slack via bridge) com `url_file` lido de Secret.

Validação local, com as ferramentas instaladas:

```bash
promtool check rules deploy/helm/ocs/files/prometheus-rules.yaml
promtool check config deploy/observability/prometheus/prometheus.yml
amtool check-config deploy/observability/alertmanager/alertmanager.yml
fluent-bit -c deploy/observability/logging/fluent-bit.yaml --dry-run
```

## Kubernetes

O chart publica `PodMonitor` (job `ocs` e `dra`, a partir do label
`app.kubernetes.io/component`), `PrometheusRule` e os dashboards em ConfigMap. Com
kube-prometheus-stack basta o Prometheus selecionar os labels do release e o sidecar do
Grafana procurar `grafana_dashboard: "1"`. O UID do datasource nos dashboards é
`prometheus`, o mesmo padrão do kube-prometheus-stack.

## SLOs e estratégia de alerta

| SLO | SLI | Objetivo (30 d) | Orçamento |
|---|---|---|---|
| Disponibilidade | CCR sem `3xxx`, `5012`, `5031` (4010/4012 são desfechos de negócio corretos) | 99,95 % | 0,05 % ≈ 21,6 min de indisponibilidade total |
| Latência | CCR respondido em até 50 ms (`le="0.05"`) | 99 % | 1 % das CCRs |

Alertas de SLO seguem o esquema multijanela e multi-burn-rate do SRE Workbook: a janela
longa mede a gravidade, a curta confirma que o problema ainda está acontecendo e faz o
alerta resolver rápido depois da correção.

| Severidade | Burn rate | Janelas | Orçamento consumido |
|---|---|---|---|
| page | 14,4× | 1 h e 5 min | 2 % em 1 h |
| page | 6× | 6 h e 30 min | 5 % em 6 h |
| ticket | 3× | 1 d e 2 h | 10 % em 1 d |
| ticket | 1× | 3 d e 6 h | 10 % em 3 d |

Regras de roteamento e inibição:

- `severity=page` vai para o plantão (repetição a cada 1 h); `severity=ticket` vai para a
  fila (repetição a cada 24 h). Sem severidade conhecida, cai na fila: nada some.
- `DRANoUpstreamAvailable` inibe `DRAUpstreamDown` e `OCSDiameterPeersMissing`: uma causa,
  um page.
- Um burn rápido (page) de um SLO inibe o burn lento (ticket) do mesmo SLO.
- Alertas de operação (`OCSHighLatencyP99` por instância, `OCSNotReady`,
  `OCSReservationExpirySpike`, `OCSCDRPipelineStalled`) e de negócio (`OCSRevenueDrop`,
  `OCSCreditLimitSpike`, `OCSOverusageLeakage`) complementam o SLO com causas e com
  receita, que o SLO técnico não enxerga. Todo alerta tem `runbook_url`.
- Recomendado em produção: um alerta *dead man's switch* sempre disparando (por exemplo o
  `Watchdog` do kube-prometheus-stack) ligado a um serviço externo, para detectar que o
  próprio pipeline de alertas parou.

## Integração com plataformas de mercado

A instrumentação é Prometheus (texto 0.0.4) e logs JSON em stdout: os dois formatos que
todas as plataformas abaixo ingerem sem agente proprietário dentro do contêiner.

### Dynatrace

- **Métricas:** com o Dynatrace Operator, anote os pods com
  `metrics.dynatrace.com/scrape: "true"`, `metrics.dynatrace.com/port: "9300"` e
  `metrics.dynatrace.com/path: "/metrics"`. Alternativa neutra: OpenTelemetry Collector
  com receiver `prometheus` exportando OTLP para `https://<tenant>/api/v2/otlp`. O
  Dynatrace só aceita métricas OTLP em **temporalidade delta**: inclua o processor
  `cumulativetodelta` antes do exporter, senão contadores e histogramas são rejeitados.
- **Logs:** o OneAgent/Log Module coleta stdout dos contêineres e reconhece JSON; os
  campos `event`, `result_code` e `session_id` viram atributos consultáveis em DQL.
- **SLOs:** recrie os SLOs com as mesmas definições (bom = CCR fora de 3xxx/5012/5031)
  para que o número do Dynatrace e o do `ocs-slo report` coincidam.

### Elastic

- **Logs:** `logging/fluent-bit.yaml` grava em data stream (`logs-ocs-<ambiente>`) com
  `write_operation create` e `_id` determinístico (retry não duplica documento). Crie um
  index template com `result_code` como `integer`, `duration_ms` como `float` e
  `event`, `node`, `session_id`, `subscriber` como `keyword`.
- **Métricas:** Elastic Agent com a integração Prometheus (scrape de `:9300/metrics`) ou
  `remote_write` do Prometheus para o Elastic. As regras continuam no Prometheus.

### Splunk

- **Logs:** saída `splunk` do Fluent Bit para o HEC com `sourcetype=ocs:json`; configure
  `KV_MODE = json` no `props.conf` desse sourcetype. O token do HEC vem de Secret, nunca do
  arquivo.
- **Métricas:** Splunk Observability via OpenTelemetry Collector (receiver `prometheus`,
  exporter `signalfx`), ou o índice de métricas do Splunk Enterprise via HEC.

### Grafana Cloud

- **Métricas:** `remote_write` do Prometheus (ou Grafana Alloy) com usuário/token de
  Secret. Mantenha as recording rules avaliadas localmente e envie apenas o necessário com
  `write_relabel_configs` (por exemplo `ocs_.*|dra_.*|namespace_job.*|up|ALERTS`), o que
  reduz séries ativas faturadas.
- **Logs:** Alloy ou Promtail para Loki com labels de stream apenas `namespace`, `pod`,
  `container`; o resto é extraído na consulta com `| json`.
- **Dashboards:** os JSON do repositório importam sem mudança se o datasource tiver UID
  `prometheus` (ou ajuste o UID no provisionamento).

## Diretrizes de cardinalidade

Custo e desempenho de qualquer backend de métricas são dominados pelo número de séries
ativas. Regras:

1. **Nunca** use como label identificadores de assinante ou de sessão: MSISDN, IMSI,
   `session_id`, Charging-Id, IP do UE. Além de séries ilimitadas, é dado pessoal (LGPD).
   Isso vai para log, mascarado, e é investigado com as consultas de
   [`docs/observability/log-queries.md`](../../docs/observability/log-queries.md).
2. Labels permitidos têm domínio fechado e pequeno: `command` (4), `request_type` (5),
   `result_code` (dezenas), `operation` (3), `outcome` (6), `service` e `zone` (do plano
   tarifário), `upstream` (número de pods OCS), `cause` (motivos de fechamento de CDR).
3. Histogramas multiplicam: séries = combinações de labels × (buckets + 3: `+Inf`, `_sum`,
   `_count`). Os 11 buckets do contrato com as ~7 combinações reais de `command` ×
   `request_type` dão cerca de 7 × 14 ≈ 100 séries por pod. Não adicione label a
   histograma sem fazer essa conta.
4. Estimativa por pod: `ocs_diameter_requests_total` ≈ comandos × tipos × result codes
   observados (algumas centenas no pior caso). Multiplique pelo número de pods e de
   ambientes antes de mudar um label.
5. Proteções no scrape: `sample_limit`, `label_limit` e `label_value_length_limit` no
   `prometheus.yml` do lab (o scrape falha inteiro e aparece como `up == 0` em vez de
   inflar o TSDB). No cluster, use os campos equivalentes do `PodMonitor`.
6. Para auditar:

   ```promql
   topk(10, count by (__name__) ({__name__=~"ocs_.*|dra_.*"}))
   count by (result_code) (ocs_diameter_requests_total)
   prometheus_tsdb_head_series
   ```

## Logs

- Um JSON por linha, campos do contrato (seção 8). `event` é o nome estável para consultas
  e alertas baseados em log; `msg` é texto livre e pode mudar.
- `subscriber` sai mascarado da aplicação (`5511*******0042`). O filtro Lua do Fluent Bit é
  defesa em profundidade: se uma regressão emitir o MSISDN completo, ele é mascarado antes
  de sair do nó.
- Backpressure: o `tail` usa buffer em disco (`storage.type filesystem`) e pausa
  a leitura quando o limite por saída é atingido; uma indisponibilidade do Elasticsearch ou
  do Splunk atrasa a entrega, não perde log, dentro do limite de disco configurado.
- Retenção: logs com dado pessoal mascarado ainda são dado pessoal se combinados com
  `session_id`; defina retenção e acesso por papel no backend.
