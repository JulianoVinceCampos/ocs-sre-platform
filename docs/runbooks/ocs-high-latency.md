# Runbook: latência alta de CCR

## Alertas

| Alerta | Severidade | Condição (resumo de `prometheus-rules.yaml`) |
|---|---|---|
| `OCSLatencyBudgetBurnFast` | page | CCRs acima de 50 ms > 14,4 % em 1 h e 5 min, ou > 6 % em 6 h e 30 min, por 2 min |
| `OCSLatencyBudgetBurnSlow` | ticket | > 3 % em 1 d e 2 h, ou > 1 % em 3 d e 6 h, por 15 min |
| `OCSHighLatencyP99` | ticket | p99 de um único pod acima de 100 ms por 15 min (pods com menos de 1 CCR/s ignorados) |

## Impacto

**Cliente.** CCR-I lento atrasa o estabelecimento da sessão de dados e o setup de chamada
VoLTE (RG 300). CCR-U lento é mais traiçoeiro: o plano concede 10 MiB por reserva e o PCEF
pede mais cota quando restam 20 % (`quota_threshold_pct = 20`), ou seja, 2 MiB. A 100 Mbit/s,
2 MiB duram 168 ms. Se o CCA-U demora mais que isso, o usuário fica parado esperando cota ou
consome acima do concedido.

**Receita.** O consumo acima do concedido sem saldo para cobrir aparece em
`ocs_overusage_units_total` (`revenue-anomaly.md`).

**Disponibilidade.** Acima de `DRA_REQUEST_TIMEOUT=2.0` s o DRA desiste e responde 3002:
latência vira indisponibilidade, e essas falhas não aparecem no SLI do OCS
(`docs/sre/slo-policy.md`, seção 2.4).

## Primeiros 5 minutos

- [ ] Reconhecer e abrir o canal do incidente.
- [ ] Um pod ou todos? (consulta 2). Um pod só aponta para recurso do pod (CPU, conexão com
      o banco); todos apontam para dependência comum (Oracle, rede) ou carga.
- [ ] Qual `request_type`? (consulta 1). Só `UPDATE` num horário redondo sugere rajada de
      virada de faixa tarifária.
- [ ] OCS ou caminho até ele? Compare o p99 do DRA com o do OCS (consulta 3).
- [ ] Já está virando erro? `dra_requests_total{result="timeout"}` crescendo é sinal de que o
      próximo alerta será de disponibilidade.
- [ ] Mudança recente: versão (`count by (version) (ocs_build_info)`), limites de CPU,
      plano tarifário, estatísticas ou plano de execução no Oracle.

## Diagnóstico

### PromQL

```promql
# 1. p99 por tipo de requisição
histogram_quantile(0.99,
  sum by (le, request_type) (rate(ocs_diameter_request_duration_seconds_bucket{command="CCR"}[5m])))

# 2. p99 por pod (já calculado pela recording rule) e carga por pod
namespace_job_instance:ocs_ccr_duration_seconds:p99_rate5m
sum by (instance) (rate(ocs_diameter_requests_total{command="CCR"}[1m]))
ocs_active_sessions

# 3. DRA contra OCS: a diferença é rede + fila do DRA
histogram_quantile(0.99, sum by (le, instance) (rate(dra_request_duration_seconds_bucket[5m])))
histogram_quantile(0.99, sum by (le) (rate(ocs_diameter_request_duration_seconds_bucket{command="CCR"}[5m])))

# 4. fração lenta (SLI) por janela
namespace_job:ocs_ccr_latency_slow:ratio_rate5m
namespace_job:ocs_ccr_latency_slow:ratio_rate1h

# 5. Nchf: se o 5G também está lento, o gargalo é comum (store, CPU), não o codec Diameter
histogram_quantile(0.99, sum by (le, operation) (rate(ocs_nchf_request_duration_seconds_bucket[5m])))

# 6. rajada de CCR-U
sum by (request_type) (rate(ocs_diameter_requests_total{command="CCR"}[1m]))

# 7. timeouts no DRA
sum by (instance) (rate(dra_requests_total{result="timeout"}[5m]))
```

### Padrões conhecidos

| Padrão | Assinatura | Explicação |
|---|---|---|
| Rajada de virada de faixa | Pico de `UPDATE` às 08:00 e às 20:00 locais em dias úteis (11:00 e 23:00 UTC; o plano usa `America/Sao_Paulo`) | O OCS limita o Validity-Time ao próximo instante de mudança de preço e envia Tariff-Time-Change. Todas as sessões ativas voltam com CCR-U no mesmo segundo |
| Assinante quente | Latência alta concentrada em poucos assinantes (logs abaixo) | Muitas sessões paralelas no mesmo assinante (M2M, roteador compartilhado) disputam o mesmo agregado: o controle otimista em `subscriber.version` gera conflito e nova tentativa em série |
| Degraus de 100 ms no p99 | p99 salta para ~100 ms, ~200 ms; CPU do pod no limite | Limite de CPU abaixo de 1 core: o CFS corta o processo em períodos de 100 ms |
| `log file sync` no Oracle | Todos os pods lentos ao mesmo tempo; `store="oracle"` | Cada débito é um commit; disco de redo lento aparece aqui primeiro |
| Desbalanceamento após restart | Um pod com bem menos `ocs_active_sessions` e outros acima da média | Rendezvous só redistribui sessões **novas**; sessões antigas continuam presas por Destination-Host até terminarem |
| p99 do DRA muito maior que o do OCS | Diferença de dezenas de ms ou mais | Rede ou fila: retransmissões TCP, janela zero, DRA saturado (`network-triage.md`) |

### Logs

Com `OCS_LOG_LEVEL=INFO`, `ccr.processed` só registra respostas diferentes de 2001. Os logs
mostram, portanto, a latência dos CCRs que também falharam (4012, 5012, 5031...). Para os
2001 lentos, a fonte é a captura (abaixo). Subir o nível para DEBUG exige reiniciar o pod e
multiplica o volume de log: não faça isso durante o incidente.

```bash
# CCRs com resposta diferente de 2001 e acima de 50 ms
kubectl -n ocs logs -l app.kubernetes.io/component=ocs --since=15m --tail=-1 --max-log-requests=10 \
  | jq -cR 'fromjson? | select(.event=="ccr.processed" and (.duration_ms // 0) > 50)
            | {ts, node, request_type, result_code, duration_ms, subscriber, peer}' \
  | head -50

# assinantes quentes entre eles
kubectl -n ocs logs -l app.kubernetes.io/component=ocs --since=15m --tail=-1 --max-log-requests=10 \
  | jq -rR 'fromjson? | select(.event=="ccr.processed" and (.duration_ms // 0) > 50) | .subscriber' \
  | sort | uniq -c | sort -rn | head -10
```

O DRA roteia por assinante (rendezvous sobre o Subscription-Id), então todas as sessões de um
assinante quente caem no mesmo pod: um pod só com p99 alto e os outros normais combina com
esse padrão.

### Comandos

```bash
kubectl -n ocs top pod -l app.kubernetes.io/component=ocs
# estrangulamento de CPU (cgroup v2): nr_throttled e throttled_usec crescendo entre duas leituras
kubectl -n ocs exec ocs-0 -- cat /sys/fs/cgroup/cpu.stat
kubectl -n ocs get statefulset ocs -o jsonpath='{.spec.template.spec.containers[0].resources}'

# Oracle (quando store="oracle")
ocs-oracle-doctor --dsn "$OCS_ORACLE_DSN" --user "$OCS_ORACLE_USER" --password-env OCS_ORACLE_PASSWORD --out doctor.md

# transações lentas na rede: captura de 60 s e análise
scripts/diameter-capture.sh -i any -p 3868 -d 60 -o /tmp/cap
ocs-pcap "$(ls -t /tmp/cap/*.pcap* | head -1)" --slow-ms 50 --top 5
```

No relatório do `ocs-oracle-doctor`, olhe nesta ordem: `log_file_sync.sql` (AVG_WAIT_MS
acima de 2 ms já pesa num OCS), `blocking_sessions.sql` (cadeias de bloqueio em
`subscriber` ou `balance_bucket`), `top_sql_elapsed.sql` (PLAN_HASH_VALUE diferente do
habitual indica troca de plano). Detalhes em `oracle-performance.md`.

No Wireshark: `diameter.cmd.code == 272 && diameter.answer_time > 0.05` lista os CCAs
lentos; `tcp.analysis.retransmission || tcp.analysis.zero_window` mostra se o tempo foi
gasto na rede.

## Mitigação (do menor para o maior risco)

| # | Ação | Quando | Custo e risco |
|---|---|---|---|
| 1 | Cortar carga não essencial (gerador de carga, reprocessamento em lote apontado para o OCS) | Carga anômala | Nenhum |
| 2 | Escalar: `kubectl -n ocs scale statefulset ocs --replicas=4` | CPU no limite em todos os pods | **Só com `OCS_STORE=oracle`.** Só sessões novas vão para o pod novo; o alívio vem conforme as sessões antigas terminam |
| 3 | DBA resolve o bloqueio ou fixa o plano anterior | Bloqueio ou troca de plano no Oracle | Matar sessão de banco desfaz a transação em curso; o OCS refaz a operação (controle otimista) |
| 4 | Ajustar limite de CPU | Estrangulamento | Reinicia os pods: usar `partition` para aplicar a um pod, medir e seguir |
| 5 | Aumentar `OCS_VALIDITY_TIME` | Rajada de CCR-U sustentada | Menos CCR-U, mas mais saldo preso por reserva e mais tempo de saldo bloqueado em queda de pod. Reinicia os pods |
| 6 | Reverter a release | Regressão de performance da versão nova | Perde as sessões de cada pod revertido |

Correção estrutural da rajada de virada de faixa: não limitar o Validity-Time na virada e
usar o Tariff-Time-Change com relatório de uso antes e depois da mudança, quando o PCEF
suportar. É decisão de produto e de arquitetura (`docs/adr/`), não de plantão.

## Escalonamento

| Situação | Quem |
|---|---|
| Página sem melhora em 15 min, ou timeouts no DRA crescendo | IC e líder de SRE |
| Oracle (`log file sync`, bloqueio, plano) | DBA de plantão |
| Diferença DRA contra OCS (rede) | Time de rede, com `network-triage.md` já executado |
| Rajada de virada de faixa recorrente | Time de charging e produto (ADR) |

## Verificação da recuperação

- [ ] `namespace_job:ocs_ccr_latency_slow:ratio_rate5m` abaixo de 0,01 por 30 min.
- [ ] `namespace_job_instance:ocs_ccr_duration_seconds:p99_rate5m` abaixo de 0,05 em todos
      os pods.
- [ ] p99 do DRA próximo do p99 do OCS (diferença de poucos ms).
- [ ] `dra_requests_total{result="timeout"}` sem crescimento.
- [ ] `ocs_overusage_units_total` sem crescimento anormal após o evento.
- [ ] Orçamento de latência registrado (`ocs-slo report --prometheus "$PROM" --json`).
