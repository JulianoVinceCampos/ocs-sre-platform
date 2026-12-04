# Contratos de interface

Este documento é a fonte única dos contratos entre os componentes: portas, variáveis de
ambiente, nomes de métricas, CLIs, esquema Oracle e convenções de arquivos. Código, Helm,
Terraform, regras do Prometheus e dashboards dependem destes nomes. Mudou aqui, muda em
todos os lugares no mesmo PR.

## 1. Componentes e portas

| Componente | Processo | Porta | Protocolo | Uso |
|---|---|---|---|---|
| OCS | `ocs-server` | 3868/TCP | Diameter (RFC 6733) | Interface Gy/Ro (DCCA, RFC 4006 / 3GPP TS 32.299) |
| OCS | `ocs-server` | 8080/TCP | HTTP/1.1 + JSON | Nchf_ConvergedCharging (5G CHF, 3GPP TS 32.291, subconjunto) |
| OCS | `ocs-server` | 9300/TCP | HTTP | `/metrics`, `/healthz`, `/readyz` |
| DRA | `ocs-dra` | 3868/TCP | Diameter | Diameter Routing Agent (proxy com afinidade por assinante: rendezvous hashing no Subscription-Id, Session-Id na falta dele) |
| DRA | `ocs-dra` | 9300/TCP | HTTP | `/metrics`, `/healthz`, `/readyz` |
| Console | `ocs-demo` | `$PORT` (8000) | HTTP + JSON | Console web e API `/api/*`; sobe no mesmo processo 2 OCS + DRA (ADR 0007) |

Imagem única: `ghcr.io/julianovincecampos/ocs-sre-platform:<tag>`, `WORKDIR /app`, usuário `10001:10001`,
configuração padrão em `/app/config`, diretório gravável em `/app/var` (CDRs e ledger).
O comando define o papel do contêiner: `ocs-demo` (padrão da imagem), `ocs-server`,
`ocs-dra` ou `ocs-loadgen`.

No `ocs-demo` os nós OCS escutam em `127.0.0.1:3871` e `127.0.0.1:3872` (portas fixas, só
dentro do contêiner), o Nchf em `127.0.0.1:8080` e o admin em `9301`, `9302` (OCS) e `9300`
(DRA). Para fora saem a porta do console e, se publicada, a 3868 do DRA.

## 2. Variáveis de ambiente

### `ocs-server`

| Variável | Padrão | Descrição |
|---|---|---|
| `OCS_ORIGIN_REALM` | `ocs.lab` | Origin-Realm |
| `OCS_ORIGIN_HOST` | `<hostname>.<realm>` | Origin-Host. No Kubernetes o hostname é o nome do pod (`ocs-0`), por isso o OCS roda como StatefulSet: identidade Diameter estável |
| `OCS_DIAMETER_LISTEN` | `0.0.0.0:3868` | Endereço Diameter |
| `OCS_HTTP_LISTEN` | `0.0.0.0:8080` | Endereço Nchf |
| `OCS_ADMIN_LISTEN` | `0.0.0.0:9300` | Métricas e probes |
| `OCS_TARIFF_FILE` | `config/tariffs.toml` | Plano tarifário |
| `OCS_SUBSCRIBERS_FILE` | `config/subscribers.toml` | Assinantes de demonstração (store `memory`) |
| `OCS_SEED_SUBSCRIBERS` | `1000` | Assinantes sintéticos gerados no boot (store `memory`) |
| `OCS_STORE` | `memory` | `memory` ou `oracle` |
| `OCS_ORACLE_DSN` | — | Ex.: `oracle:1521/FREEPDB1` |
| `OCS_ORACLE_USER` / `OCS_ORACLE_PASSWORD` | — | Credenciais (Secret no Kubernetes) |
| `OCS_DATA_DIR` | `var` | Raiz dos CDRs (`var/cdr`) e do ledger (`var/ledger`) |
| `OCS_VALIDITY_TIME` | `600` | Validity-Time padrão (s) |
| `OCS_DRAIN_SECONDS` | `10` | Tempo de drenagem no SIGTERM |
| `OCS_WATCHDOG_INTERVAL` | `30` | Tw do Device-Watchdog (RFC 3539) |
| `OCS_LOG_LEVEL` | `INFO` | Nível de log (JSON em stdout) |

### `ocs-dra`

| Variável | Padrão | Descrição |
|---|---|---|
| `DRA_ORIGIN_HOST` / `DRA_ORIGIN_REALM` | `<hostname>.ocs.lab` / `ocs.lab` | Identidade |
| `DRA_LISTEN` | `0.0.0.0:3868` | Clientes (PCEF/PGW, SMF via IWF, IMS AS, SMSC) |
| `DRA_ADMIN_LISTEN` | `0.0.0.0:9300` | Métricas e probes |
| `DRA_UPSTREAMS` | — | Lista estática `host:porta,host:porta` |
| `DRA_UPSTREAM_DNS` | — | Nome resolvido periodicamente (Service headless), ex.: `ocs-headless.ocs.svc.cluster.local:3868` |
| `DRA_DISCOVERY_INTERVAL` | `10` | Intervalo de descoberta (s) |
| `DRA_REQUEST_TIMEOUT` | `2.0` | Timeout por requisição encaminhada (s) |
| `DRA_WATCHDOG_INTERVAL` | `6` | Tw para os upstreams |

### `ocs-demo`

| Variável | Padrão | Descrição |
|---|---|---|
| `PORT` / `HOST` | `8000` / `0.0.0.0` | Console web (Render, Koyeb e Hugging Face injetam `PORT`) |
| `OCS_DEMO_DATA` | `<tmp>/ocs-demo` (imagem: `/app/var/demo`) | CDRs, ledger e pcaps; se o diretório pedido não for gravável, cai para `<tmp>/ocs-demo` |
| `OCS_DEMO_DIAMETER` | `0.0.0.0:3868` | Endereço do DRA |
| `OCS_DEMO_ADMIN` | `9301,9302,9300` | Portas admin dos dois OCS e do DRA |
| `OCS_DEMO_SYNTHETIC` | `300` | Assinantes sintéticos além dos 4 de `config/subscribers.toml` |
| `OCS_DEMO_TRAFFIC` | `3` | Sessões por segundo do tráfego de fundo (0 desliga) |
| `OCS_DEMO_AUTOHEAL` | `600` | Segundos após a última ação de caos até restaurar nós derrubados e falhas injetadas (0 desliga) |
| `OCS_DEMO_REPO_URL` | `https://github.com/JulianoVinceCampos/ocs-sre-platform` | Links "ver código" do console |
| `OCS_DEMO_EXAMPLES` | `examples` (imagem: `/app/examples`) | Contrato e incidentes de exemplo da ferramenta de SLA |

## 3. Métricas Prometheus

Todas expostas em `:9300/metrics` (formato de exposição texto 0.0.4).

### OCS

| Métrica | Tipo | Labels |
|---|---|---|
| `ocs_build_info` | gauge (=1) | `version`, `store`, `node` |
| `ocs_diameter_requests_total` | counter | `command` (`CCR`,`CER`,`DWR`,`DPR`), `request_type` (`INITIAL`,`UPDATE`,`TERMINATION`,`EVENT`,`NONE`), `result_code` |
| `ocs_diameter_request_duration_seconds` | histogram | `command`, `request_type` — buckets `.001 .0025 .005 .01 .025 .05 .1 .25 .5 1 2.5` |
| `ocs_nchf_requests_total` | counter | `operation` (`create`,`update`,`release`), `status` (HTTP) |
| `ocs_nchf_request_duration_seconds` | histogram | `operation` |
| `ocs_active_sessions` | gauge | — |
| `ocs_active_reservations` | gauge | — |
| `ocs_reservations_expired_total` | counter | — |
| `ocs_quota_outcomes_total` | counter | `outcome` (`granted`,`final_unit`,`credit_limit_reached`,`service_denied`,`user_unknown`,`rating_failed`) |
| `ocs_charged_amount_micros_total` | counter | `service` (`data`,`voice`,`sms`,...), `zone` |
| `ocs_units_consumed_total` | counter | `service`, `unit` (`bytes`,`seconds`,`events`) |
| `ocs_overusage_units_total` | counter | `service` — uso reportado acima do concedido sem saldo para cobrir (vazamento de receita) |
| `ocs_duplicate_requests_total` | counter | — |
| `ocs_cdr_records_total` | counter | `cause` |
| `ocs_diameter_peers_connected` | gauge | — |
| `ocs_ready` | gauge | — |

**SLI de disponibilidade.** Resposta ruim = `result_code=~"3[0-9]{3}|5012|5031"` (erro de
protocolo, sobrecarga, falha interna, falha de tarifação). `4010` e `4012` são desfechos de
negócio corretos (serviço negado, crédito esgotado) e contam como **bons**. Exceção no
processamento do CCR (store fora, disco de CDR cheio) é respondida 5012 pela própria
aplicação Gy e **entra** na métrica (evento `ccr.failed`; teste
`test_processing_failure_is_answered_5012_and_counted_in_the_sli`). O tráfego Nchf
(`ocs_nchf_requests_total`) ainda não faz parte do SLI.

**SLI de latência.** CCR respondido em até 50 ms (`le="0.05"`).

**SLOs.** Disponibilidade 99,95 % e latência 99 % em janela de 30 dias.

### DRA

| Métrica | Tipo | Labels |
|---|---|---|
| `dra_requests_total` | counter | `upstream`, `result` (`routed`,`no_upstream`,`loop`,`timeout`,`error`) |
| `dra_request_duration_seconds` | histogram | — (mesmos buckets) |
| `dra_upstream_up` | gauge | `upstream` (Origin-Host do OCS) |
| `dra_failovers_total` | counter | — |
| `dra_client_connections` | gauge | — |

**SLI de borda.** O SLI do OCS não vê o que o DRA recusa sozinho (3002 com o OCS fixado
por Destination-Host fora do ar, nenhum upstream, laço 3005, timeout). As regras do grupo
`dra-sli.rules` calculam `namespace_job:dra_requests_failed:ratio_rate5m` e `:ratio_rate1h`
sobre `result=~"no_upstream|loop|timeout|error"`, e `DRAEdgeAvailabilityBurnFast` pagina com o
mesmo par 14,4× (1 h e 5 min) do OCS. Fora do `config/slo.toml`: o `ocs-slo report` ainda
apura só o SLI do OCS. Requisição respondida pelo OCS conta como `routed`, mesmo com 5012.

## 4. CLIs (console scripts)

| Comando | Módulo | Função |
|---|---|---|
| `ocs-demo` | `ocs.demo.app:main` | Console web: 2 OCS + DRA + tráfego, simulador, caos e ferramentas |
| `ocs-server` | `ocs.server:main` | OCS (Gy + Nchf + admin) |
| `ocs-dra` | `ocs.dra.proxy:main` | Diameter Routing Agent |
| `ocs-loadgen` | `ocs.tools.loadgen:main` | Gerador de tráfego Gy (simula PGW/SMF) com captura pcap |
| `ocs-pcap` | `ocs.tools.diameter_pcap:main` | Análise de capturas Diameter (pcap/pcapng) |
| `ocs-netprobe` | `ocs.tools.netprobe:main` | Diagnóstico L3/L4/L7 de um peer Diameter |
| `ocs-oracle-doctor` | `ocs.tools.oracle_doctor:main` | Relatório de performance Oracle |
| `ocs-oracle-schema` | `ocs.store.oracle:schema_main` | Aplica `db/oracle/schema/*.sql` |
| `ocs-ra` | `ocs.tools.revenue_assurance:main` | Conciliação CDR × ledger |
| `ocs-slo` | `ocs.sre.slo:main` | Error budget, burn rate e gate de deploy |
| `ocs-vendor-sla` | `ocs.sre.vendor_sla:main` | Apuração de SLA e créditos de fornecedores |

## 5. Alvos do Makefile

`make help` lista tudo. Principais: `make install` (`pip install -e .[dev]`), `make test`,
`make lint` (ruff), `make typecheck` (mypy), `make check` (os três), `make console`
(`ocs-demo` em http://localhost:8000), `make demo` (`scripts/demo.sh`: 2 OCS + DRA + carga
+ pcap + conciliação, sem Docker), `make chaos` (`scripts/chaos-demo.sh`, game day contra o
console), `make docker` / `make docker-run`, `make compose-up` / `make compose-down`,
`make load`, `make helm-lint`, `make tf-validate`, `make clean`.

## 6. Esquema Oracle

Arquivos em `db/oracle/schema/` aplicados em ordem lexicográfica. Convenção compatível com
SQL*Plus e com o aplicador em Python: **toda instrução termina com uma linha contendo
apenas `/`**. SQL comum é escrito **sem** `;` final; blocos PL/SQL mantêm o `END;`.

```
subscriber        (subscriber_id VARCHAR2(20) PK  -- MSISDN E.164 sem '+'
                   imsi VARCHAR2(15) UNIQUE, status VARCHAR2(12) ('ACTIVE','SUSPENDED','TERMINATED'),
                   tariff_plan VARCHAR2(40), version NUMBER(19) DEFAULT 0, created_at, updated_at)
balance_bucket    (subscriber_id FK, bucket_id VARCHAR2(40), PK(subscriber_id, bucket_id),
                   kind VARCHAR2(10) ('MONETARY','DATA','VOICE','SMS'),
                   rating_groups VARCHAR2(200) NULL  -- lista "100,101"; NULL = todos
                   amount NUMBER(20), reserved NUMBER(20) DEFAULT 0, priority NUMBER(5),
                   expires_at TIMESTAMP NULL,
                   CHECK (amount >= 0 AND reserved >= 0 AND reserved <= amount))
reservation       (reservation_id VARCHAR2(64) PK, subscriber_id FK, session_id VARCHAR2(255),
                   rating_group NUMBER(10), unit VARCHAR2(10), granted NUMBER(20),
                   created_at, expires_at TIMESTAMP,
                   status VARCHAR2(10) ('ACTIVE','COMMITTED','RELEASED','EXPIRED'))
reservation_alloc (reservation_id FK, bucket_id, subscriber_id, units NUMBER(20),
                   service_units NUMBER(20), PK(reservation_id, bucket_id))
ledger            (ledger_id NUMBER IDENTITY, subscriber_id, session_id, reservation_id,
                   bucket_id, rating_group, delta NUMBER(20), service_units NUMBER(20),
                   reason VARCHAR2(12) ('DEBIT','REFUND','TOPUP','EXPIRY'),
                   created_at TIMESTAMP)  -- particionada por mês (INTERVAL)
cdr               (cdr_id VARCHAR2(64) PK..., session_id, subscriber_id, node, service,
                   rating_group, unit, units_used, charged_micros, zone, cause,
                   opened_at, closed_at, created_at)  -- particionada por dia (INTERVAL)
```

Quem grava o quê: o `OracleStore` escreve `subscriber`, `balance_bucket` (MERGE, nunca
apaga), `reservation`, `reservation_alloc` e `ledger` na mesma transação, nessa ordem, o
que respeita as FKs. A tabela `cdr` é o destino de carga do mediador/billing: a aplicação
grava CDR sempre em JSON Lines (`var/cdr`), com qualquer store, e não escreve nessa tabela.
Com o store Oracle também não há ledger em arquivo; para o `ocs-ra`, exporte a tabela
`ledger` em JSON Lines (procedimento em `docs/runbooks/revenue-anomaly.md`).

Datas: todas as colunas de data são `TIMESTAMP(6)` **em UTC** (padrão
`SYS_EXTRACT_UTC(SYSTIMESTAMP)`); a aplicação grava e lê UTC, sem ambiguidade de fuso.

Concorrência: controle otimista no agregado `subscriber.version`
(`UPDATE subscriber SET version = version + 1 WHERE subscriber_id = :id AND version = :v`);
zero linhas afetadas = conflito, a aplicação refaz a operação. O `CHECK` de
`balance_bucket` é a última linha de defesa contra saldo negativo.

O pacote `abmf_pkg` traz `expire_reservations(p_batch_size)` (função; retorna quantas expirou),
chamada por `abmf_pkg.run_housekeeping` no job `DBMS_SCHEDULER` `OCS_HOUSEKEEPING` a cada minuto: devolve ao saldo as reservas vencidas de nós que caíram
sem liberar (sem vazamento de saldo reservado).

Consultas de troubleshooting em `db/oracle/troubleshooting/` (uma instrução por arquivo,
terminada por `/`, sem comandos `SET`, colunas com os aliases abaixo; usadas pelo
`ocs-oracle-doctor` e também diretamente no SQL*Plus/SQLcl):

| Arquivo | Colunas |
|---|---|
| `top_sql_elapsed.sql` | `SQL_ID, PLAN_HASH_VALUE, EXECUTIONS, ELAPSED_MS_PER_EXEC, CPU_MS_PER_EXEC, BUFFER_GETS_PER_EXEC, ROWS_PER_EXEC, SQL_TEXT` |
| `wait_events_ash.sql` | `EVENT, WAIT_CLASS, SAMPLES, PCT` (últimos 15 min; requer Diagnostics Pack) |
| `blocking_sessions.sql` | `LVL, SID, SERIAL, USERNAME, BLOCKING_SESSION, EVENT, SECONDS_IN_WAIT, SQL_ID, OBJECT_NAME` |
| `log_file_sync.sql` | `EVENT, TOTAL_WAITS, AVG_WAIT_MS` |
| `hot_segments.sql` | `OWNER, OBJECT_NAME, STATISTIC_NAME, VALUE` |
| `tablespace_usage.sql` | `TABLESPACE_NAME, USED_MB, MAX_MB, USED_PCT` |
| `stale_reservations.sql` | `STATUS, CNT, OLDEST_EXPIRES_AT` |

## 7. Observabilidade: fonte única

- Regras Prometheus: `deploy/helm/ocs/files/prometheus-rules.yaml` (chave `groups:` no topo).
  O chart embute no `PrometheusRule`; o `compose.yaml` monta o mesmo arquivo no Prometheus.
- Dashboards Grafana: `deploy/helm/ocs/files/dashboards/*.json`. O chart publica em
  ConfigMap com label `grafana_dashboard: "1"`; o compose provisiona do mesmo diretório.

## 8. Logs estruturados

JSON por linha em stdout. Campos fixos: `ts` (RFC 3339 UTC, ms), `level`, `logger`, `msg`,
`node`. Campos de contexto quando aplicáveis: `event`, `session_id`, `subscriber`
(mascarado, LGPD: `5511*******0042`), `request_type`, `request_number`, `result_code`,
`duration_ms`, `peer`, `reason`, `rating_group`, `from`/`to` (failover do DRA), `count`,
`actor` (apelido anônimo do visitante da console que fez a ação),
`exc` (traceback).

Valores de `event` que o código emite (nome estável para consulta e alerta; `msg` pode mudar):

| `event` | Nível | Quando |
|---|---|---|
| `ccr.processed` | DEBUG se 2001, INFO nos demais | Todo CCR respondido. No nível padrão (INFO) só aparecem as respostas diferentes de 2001 |
| `ccr.failed` | ERROR | Exceção ao processar um CCR; respondido 5012 e contado no SLI |
| `credit.limit_reached` | INFO | Reserva negada em sessão (normalmente 4012, saldo esgotado) |
| `reservation.expired` | INFO | Varredura que devolveu reservas vencidas; agregado (`count`), sem `session_id` |
| `peer.connected` / `peer.disconnected` | INFO | Capabilities Exchange concluído / conexão encerrada |
| `dra.failover` | WARNING | Requisição reenviada a outro OCS com o bit T |
| `node.started` / `dra.started` | INFO | Processo pronto para tráfego |
| `node.crashed` | WARNING | Parada sem drenagem: conexões abortadas, sessões em memória perdidas (`sessions_lost`); no console, o caos "derrubar nó" |
| `shutdown.drain` | INFO | SIGTERM: início da drenagem |
| `demo.started`, `demo.info`, `demo.load`, `demo.chaos` | INFO | Só no `ocs-demo`: o mesmo texto do quadro "Eventos" do console; ações de visitantes levam `actor` |
| `demo.challenge` | INFO | Só no `ocs-demo`: desafio do plantão iniciado, cura errada (+20 s), resolvido ou expirado |
| `demo.login` | INFO | Só no `ocs-demo`: visitante entrou com um usuário de demonstração (`POST /api/login`); `actor` é o apelido anônimo, o texto leva o papel fictício |
| `demo.incident` / `demo.recovery` | INFO | Só no `ocs-demo`: incidente aberto pelo SLI do DRA (3 de 6 s fora do normal), detectado pelo primeiro alerta de página, encerrado após 10 s de SLI normal |

Não existe evento por CDR gravado (seria uma linha por sessão). A prova de gravação é
`ocs_cdr_records_total` e o arquivo `var/cdr/cdr-<nó>-AAAAMMDDHH.jsonl` crescendo. O
`msg="request handler failed"` (ERROR, sem `event`) é o último recurso do peer Diameter para
exceções fora do processamento de CCR; esse 5012 não entra na métrica.

## 9. Alertas e runbooks

| Alerta | Severidade | Runbook |
|---|---|---|
| `OCSAvailabilityBudgetBurnFast` | page | `docs/runbooks/ocs-slo-burn.md` |
| `OCSAvailabilityBudgetBurnSlow` | ticket | `docs/runbooks/ocs-slo-burn.md` |
| `OCSLatencyBudgetBurnFast` | page | `docs/runbooks/ocs-high-latency.md` |
| `OCSLatencyBudgetBurnSlow` | ticket | `docs/runbooks/ocs-high-latency.md` |
| `OCSHighLatencyP99` | ticket | `docs/runbooks/ocs-high-latency.md` |
| `OCSNotReady` | ticket | `docs/runbooks/ocs-slo-burn.md` |
| `OCSDiameterPeersMissing` | page | `docs/runbooks/diameter-peer-down.md` |
| `DRAEdgeAvailabilityBurnFast` | page | `docs/runbooks/diameter-peer-down.md` |
| `DRAUpstreamDown` | ticket | `docs/runbooks/diameter-peer-down.md` |
| `DRANoUpstreamAvailable` | page | `docs/runbooks/diameter-peer-down.md` |
| `OCSReservationExpirySpike` | ticket | `docs/runbooks/reservation-leak.md` |
| `OCSCDRPipelineStalled` | page | `docs/runbooks/cdr-pipeline-stalled.md` |
| `OCSRevenueDrop` | page | `docs/runbooks/revenue-anomaly.md` |
| `OCSCreditLimitSpike` | ticket | `docs/runbooks/revenue-anomaly.md` |
| `OCSOverusageLeakage` | ticket | `docs/runbooks/revenue-anomaly.md` |

Também existem `docs/runbooks/network-triage.md` (árvore de decisão L3/L4/L7) e
`docs/runbooks/oracle-performance.md`.

`DRAUpstreamDown` usa `dra_upstream_up == 0`: quando o pod do OCS é apagado (e não só
travado), a descoberta DNS remove o upstream e a série some, então o alerta não dispara.
Essa perda aparece em `DRAEdgeAvailabilityBurnFast` (3002 e timeouts na borda) e em
`OCSDiameterPeersMissing`.

## 10. Uso das ferramentas

```
ocs-demo                                                           # variáveis na seção 2
ocs-loadgen --target HOST:PORT [--sessions 200] [--concurrency 20] [--connections 2]
            [--updates 3] [--usage-bytes 2000000] [--sms-ratio 0.2] [--roaming-ratio R]
            [--msisdn-start 5511991000000] [--subscribers 1000] [--seed N]
            [--think-time S] [--pcap FILE] [--json]
ocs-pcap FILE [--json] [--top 5] [--slow-ms 50]
ocs-netprobe HOST:PORT [--count 5] [--timeout 3] [--json]
      saída: 0 ok | 2 DNS | 3 TCP recusado (RST) | 4 TCP timeout (filtrado) | 5 CER falhou
             | 6 DWR sem resposta | 64 argumentos inválidos (EX_USAGE; o 2 do argparse seria lido como DNS)
ocs-ra --cdr-dir var/cdr --ledger-dir var/ledger [--json]
      saída 1 se houver divergência de valor (mismatch) ou CDR cobrado sem débito (cdr_only);
      débito sem CDR (ledger_only) só aparece no relatório, porque sessão ainda aberta na
      apuração é normal. Se persistir depois do CCR-T, é CDR perdido. Só entram débitos
      monetários DEBIT/REFUND; TOPUP e EXPIRY ficam fora
ocs-oracle-doctor --dsn DSN --user USER [--password-env VAR] [--no-diag-pack] [--out FILE]
ocs-oracle-schema apply --dsn DSN --user USER [--password-env VAR] [--dir db/oracle/schema]
ocs-slo report --prometheus URL [--slo config/slo.toml] [--json]
ocs-slo gate   --prometheus URL [--slo config/slo.toml] [--min-budget 0.0] [--max-burn 14.4]
ocs-slo calc   --objective 99.95 --good N --total N [--window-days 30] [--elapsed-days D]
ocs-vendor-sla --contract FILE.toml --incidents FILE.csv --period 2026-11 [--out FILE.md]
scripts/net-triage.sh HOST PORT [REALM]
scripts/diameter-capture.sh [-i IFACE] [-p 3868] [-d SEGUNDOS] [-o DIR]
scripts/k8s-triage.sh [NAMESPACE]
```

## 11. Dados de demonstração

Plano tarifário `config/tariffs.toml` (moeda BRL, ISO 4217 = 986; PLMN de teste `00101`):

| Rating-Group | Serviço | Unidade | Observação |
|---|---|---|---|
| 100 | `data` (internet) | bytes | tarifado |
| 101 | `data` (redes sociais) | bytes | consome primeiro o pacote social |
| 999 | `data` (autoatendimento) | bytes | zero-rating |
| 300 | `voice` (VoLTE/IMS) | seconds | cadência 30/6 |
| 400 | `sms` | events | evento imediato (IEC) |

Assinantes de demonstração (`config/subscribers.toml` e `db/oracle/schema/090_seed_demo.sql`):

| MSISDN | IMSI | Situação | Saldos |
|---|---|---|---|
| 5511990000001 | 001010000000001 | ACTIVE | R$ 50,00; dados 1 GiB (RG 100); social 2 GiB (RG 101); voz 6000 s (RG 300); 100 SMS (RG 400) |
| 5511990000002 | 001010000000002 | ACTIVE | R$ 0,50 (demonstra Final-Unit-Indication) |
| 5511990000003 | 001010000000003 | SUSPENDED | R$ 10,00 (demonstra 4010) |
| 5511990000004 | 001010000000004 | ACTIVE | sem saldo (demonstra 4012) |

Sintéticos (`OCS_SEED_SUBSCRIBERS`): MSISDN `5511991000000 + i`, IMSI `001010100000000 + i`,
R$ 20,00 e 500 MiB de dados (RG 100), plano `PRE-PAGO-LAB`.

Usuários de demonstração da console (`src/ocs/demo/live.py`, `GET /api/users`), todos fictícios e
com a mesma senha `plantao2026`, mostrada na própria tela de entrada. Entrar não protege nada (a
API continua aberta): só escolhe a missão e a página inicial, e o ranking do desafio continua no
apelido anônimo do navegador.

| Usuário | Nome | Papel | Página inicial |
|---|---|---|---|
| `lia.plantao` | Lia Moreira | Plantonista N1 | Caos e carga (desafio do plantão) |
| `rafael.sre` | Rafael Duarte | SRE | SLO e alertas |
| `bruna.ops` | Bruna Tavares | Gerente de operações | Visão geral |
| `caio.receita` | Caio Nunes | Analista de receita | Simulador de rede |
