# Experimentos de caos (Chaos Mesh)

Quatro experimentos que exercitam as decisões do chart `deploy/helm/ocs`: failover do DRA,
identidade estável do StatefulSet, watchdog Diameter, probes e o que os SLIs enxergam (e o
que não enxergam). Rodam em laboratório (kind ou o ambiente `dev` de `deploy/terraform`),
com carga sintética do `ocs-loadgen`.

| Arquivo | Falha injetada | Duração |
|---|---|---|
| [`network-delay-dra-to-ocs.yaml`](network-delay-dra-to-ocs.yaml) | +100 ms (jitter 20 ms) DRA → OCS | 5 min |
| [`stress-cpu-ocs.yaml`](stress-cpu-ocs.yaml) | CPU em 1 pod OCS (2 workers, 90 %) | 5 min |
| [`pod-kill-ocs.yaml`](pod-kill-ocs.yaml) | 1 pod OCS morto sem graça (SIGKILL) | instantâneo |
| [`network-partition-dra-to-ocs-0.yaml`](network-partition-dra-to-ocs-0.yaml) | partição DRA → `ocs-0` | 3 min |

A ordem da tabela é a ordem recomendada no game day: do que não deve gerar erro ao mais
disruptivo.

**Pré-requisitos:** Chaos Mesh ≥ 2.6 no namespace `chaos-mesh` com o runtime do nó
(`chaosDaemon.runtime=containerd`, `chaosDaemon.socketPath=/run/containerd/containerd.sock`
no EKS); release `ocs` no namespace `ocs` (os seletores usam `app.kubernetes.io/instance:
ocs`); Prometheus com as regras de `deploy/helm/ocs/files/prometheus-rules.yaml`;
kube-state-metrics para os sinais de restart.

## Estado estável

Mesmos SLIs do contrato (`docs/architecture/interfaces.md`, seção 3), medidos em dois pontos:
no OCS (o que o servidor respondeu) e no DRA (o que o cliente recebeu). A diferença entre os
dois é parte do que os experimentos revelam.

| Sinal | PromQL | Estado estável |
|---|---|---|
| Disponibilidade no OCS | `sum(rate(ocs_diameter_requests_total{command="CCR",result_code!~"3[0-9]{3}\|5012\|5031"}[5m])) / sum(rate(ocs_diameter_requests_total{command="CCR"}[5m]))` | ≥ 0,9995 |
| Disponibilidade na borda (DRA) | `sum(rate(dra_requests_total{result="routed"}[5m])) / sum(rate(dra_requests_total[5m]))` | ≥ 0,9995 |
| Latência no OCS (SLI) | `sum(rate(ocs_diameter_request_duration_seconds_bucket{command="CCR",le="0.05"}[5m])) / sum(rate(ocs_diameter_request_duration_seconds_count{command="CCR"}[5m]))` | ≥ 0,99 |
| Latência na borda (SLI) | `sum(rate(dra_request_duration_seconds_bucket{le="0.05"}[5m])) / sum(rate(dra_request_duration_seconds_count[5m]))` | ≥ 0,99 |
| p99 na borda | `histogram_quantile(0.99, sum by (le) (rate(dra_request_duration_seconds_bucket[1m])))` | linha de base medida |
| Anel de cada DRA | `sum by (pod) (dra_upstream_up)` | = réplicas do OCS |
| Failovers | `sum(increase(dra_failovers_total[10m]))` | 0 |
| Pods OCS prontos | `sum(ocs_ready)` | = réplicas |
| Peers por OCS | `min(ocs_diameter_peers_connected)` | = réplicas do DRA |
| Reservas vencidas | `sum(increase(ocs_reservations_expired_total[10m]))` | linha de base medida |
| Burn rate rápido | `(1 - <disponibilidade com [1h]>) / (1 - 0.9995)` | < 14,4 |

Para acompanhar ao vivo: `sum by (result_code) (rate(ocs_diameter_requests_total{command="CCR"}[1m]))`
e `sum by (result) (rate(dra_requests_total[1m]))`.

**Perfil de carga de referência** (usado nas estimativas abaixo): `ocs-loadgen --updates 3
--sms-ratio 0.2`. Cada sessão de dados gera 5 CCRs (I, 3 × U, T) e cada SMS 1 CCR-EVENT, então
~76 % dos CCRs são CCR-U/T, que carregam `Destination-Host` e ficam presos ao pod que abriu a
sessão. Com 3 pods OCS, cada pod é dono de ~25 % de todo o tráfego de CCR.

**Error budget:** disponibilidade 99,95 % em 30 dias = 0,05 % das requisições. A `R` CCR/s, o
budget mensal é `0,0005 × R × 2.592.000 ≈ 1.296 × R` respostas ruins (a 500 CCR/s, ~648 mil).
Latência 99 % = 1 % das requisições acima de 50 ms (~432 min de violação total por mês).

## Condições gerais de aborto

Qualquer uma encerra o experimento na hora (ver [Abortar](#abortar)):

- `DRANoUpstreamAvailable` disparou (perda total, fora de qualquer hipótese);
- mais de um pod OCS fora: `sum(ocs_ready) < <réplicas> - 1`;
- restart em pod que não é alvo: `sum by (pod) (increase(kube_pod_container_status_restarts_total{namespace="ocs"}[5m])) > 0`;
- `OCSCDRPipelineStalled` disparou;
- erro na borda acima do teto do experimento (definido em cada um);
- qualquer sinal fora do laboratório (outro namespace, outro cluster, alerta de outro time).

## Experimento 1: latência DRA → OCS

**Hipótese.** Com +100 ms ± 20 ms nos pacotes DRA → OCS nenhuma requisição falha (o
`DRA_REQUEST_TIMEOUT` é 2 s, o Tw do watchdog é 6 s) e o p99 na borda sobe ~100 ms, visível
no painel do DRA do dashboard `ocs-overview`. O histograma do OCS mede só o tempo de
processamento interno e não deve se mover; como as regras de
`deploy/helm/ocs/files/prometheus-rules.yaml` calculam o SLI de latência a partir dele,
`OCSLatencyBudgetBurnFast/Slow` **não** devem disparar. Confirmar isso é o objetivo: medir a
lacuna de detecção, não só a resiliência.

**Raio de impacto.** Todo o tráfego DRA → OCS (todos os pods), só latência; as respostas
voltam sem atraso. Namespace `ocs`, 5 min.

**Aborto específico.** Disponibilidade na borda < 0,999 (o experimento não deveria gerar erro
nenhum) ou `increase(dra_failovers_total[5m]) > 0` (watchdog sensível demais).

**Comportamento esperado.**

| Sinal | Esperado |
|---|---|
| Disponibilidade (OCS e borda) | inalterada |
| p99 na borda | linha de base + ~100–120 ms |
| SLI de latência na borda | cai para perto de 0 durante o experimento |
| SLI de latência no OCS | inalterado |
| `dra_failovers_total` | sem incremento |

**Impacto em SLO.** Medido no OCS: nenhum. Medido na borda: 5 min com quase todo CCR acima
de 50 ms ≈ 1,2 % do budget mensal de latência. **O aprendizado central:** com o SLO de
latência e os alertas `OCSLatencyBudgetBurn*` calculados só a partir de
`ocs_diameter_request_duration_seconds`, uma degradação de rede entre DRA e OCS (ou um DRA
saturado) não consome budget nem pagina. Item de ação esperado: SLI de latência voltado ao
cliente a partir de `dra_request_duration_seconds`, com o mesmo esquema de burn rate.

## Experimento 2: CPU em um pod OCS

**Hipótese.** A latência do pod estressado sobe e afeta só a fatia dele (~1/3 do tráfego);
as probes não transformam lentidão em queda: nenhum restart por liveness (3 × 10 s com
timeout 2 s), no máximo uma oscilação de readiness, que tira o pod do anel do DRA para
sessões novas (descarte de carga) sem derrubar as sessões presas a ele.

**Raio de impacto.** Um pod OCS e, como o chart não define limite de CPU, os vizinhos do
mesmo nó (possivelmente um DRA). Confira o nó antes:
`kubectl -n ocs get pod -l app.kubernetes.io/component=ocs -o wide`.

**Aborto específico.** Restart do contêiner alvo (a hipótese das probes falhou: registre e
aborte) ou p99 na borda > 1 s (perto do timeout de 2 s do DRA).

**Comportamento esperado.**

| Sinal | Esperado |
|---|---|
| p99 do pod alvo (`ocs_diameter_request_duration_seconds` filtrado por `pod`) | sobe |
| SLI de latência agregado | cai na proporção da fatia do pod. `OCSHighLatencyP99` (p99 por instância > 100 ms com `for: 15m`) não chega a disparar em 5 min: o sinal é a série `namespace_job_instance:ocs_ccr_duration_seconds:p99_rate5m` do alvo |
| Restarts | nenhum |
| `ocs_ready` do alvo | 1, ou oscilação curta |
| HPA do OCS (só `store=oracle`) | pode escalar: o estresse eleva a média de CPU sem aumento de demanda |

**Impacto em SLO.** Sem erros de disponibilidade. Latência: proporcional ao tempo em que o
pod fica acima de 50 ms × fatia de ~25–33 %. O efeito no HPA é o segundo aprendizado: CPU é
um proxy de demanda; escalar o OCS por taxa de CCR (métrica customizada) seria mais fiel.

## Experimento 3: morte abrupta de um pod OCS

**Hipótese.** O DRA percebe o fechamento da conexão Diameter na hora (sem esperar watchdog),
registra failover e manda os CCR-I da fatia do pod morto para os sobreviventes pelo rendezvous
hashing. CCR-U/T com `Destination-Host` do pod morto recebem `3002` até ele voltar. O
StatefulSet recria o pod com o mesmo nome, o mesmo Origin-Host e o mesmo PVC; o DRA
reconecta na descoberta seguinte, sem intervenção.

**Raio de impacto.** Um pod OCS (escolhido pelo Chaos Mesh) e as sessões abertas nele. O PDB
**não** é testado: o Chaos Mesh apaga o pod direto, não usa a Eviction API.

**Aborto específico.** O pod não volta a Ready em 3 min (PVC preso em outra zona,
startupProbe falhando), ou erro na borda > 35 % por mais de 1 min (mais que a fatia de um
pod).

**Comportamento esperado.**

| t | Evento |
|---|---|
| 0 | SIGKILL. Conexões do pod fecham; transações em voo nele falham na borda |
| ~0 | `dra_upstream_up{upstream="ocs-N.ocs.lab"}` = 0, `dra_failovers_total` +1 por DRA |
| 0–60 s | Pod recriado. Se for para outro nó, o volume EBS precisa desanexar e anexar (dezenas de segundos) e continua na mesma AZ |
| +10 s após Ready | DRA reconecta (CER/CEA); anel completo de novo |
| até 600 s | Reservas das sessões perdidas liberadas por Validity-Time (`oracle`: job `abmf_pkg.expire_reservations`; conferir com `db/oracle/troubleshooting/stale_reservations.sql`) |

No modo `memory` o pod volta com saldos recém-semeados: o consumo registrado em memória se
perde (CDRs e ledger já gravados em `/app/var` continuam no PVC). É a demonstração prática de
por que `memory` é só laboratório e por que o HPA do OCS é proibido nesse modo.

**Impacto em SLO.** Na borda, erros só da fatia do pod morto pelo tempo até ele voltar: a
500 CCR/s, 60 s fora ≈ `0,25 × 500 × 60` = 7.500 respostas ruins ≈ 1,2 % do budget mensal
(teto: na prática o PGW encerra parte dessas sessões depois do primeiro `3002`). Os `3002`
saem do DRA e não entram no SLI do OCS; nenhum alerta de burn rate é esperado.

## Experimento 4: partição DRA → ocs-0

**Hipótese.** Falha cinzenta: `ocs-0` continua Running e Ready (as probes vêm do kubelet do
nó, não do DRA) e o DNS headless continua a publicá-lo. Em até ~2 × `DRA_WATCHDOG_INTERVAL`
(12 s) os DRAs o marcam como fora por DWR sem resposta (requisições em voo falham antes, no
timeout de 2 s), contam failover e o mantêm fora do anel **mesmo com o DNS ainda retornando
o endereço**. Sessões novas vão para `ocs-1`/`ocs-2`; CCR-U/T com `Destination-Host:
ocs-0.ocs.lab` recebem `3002`. Quando a partição acaba, os DRAs reconectam sozinhos. As
reservas das sessões presas no `ocs-0` são devolvidas por vencimento do Validity-Time, sem
vazamento de saldo.

**Raio de impacto.** Só o caminho DRA → `ocs-0`; `ocs-1` e `ocs-2` intactos; 3 min.

**Aborto específico.** Erro na borda > 35 % por mais de 1 min, `sum by (pod)
(dra_upstream_up)` < réplicas − 1 em qualquer DRA (a partição vazou para outros pods) ou o
DRA continua tentando o `ocs-0` depois que deveria tê-lo tirado do anel (a partir de T0 + 60 s,
`sum(increase(dra_requests_total{upstream="ocs-0.ocs.lab",result="timeout"}[30s])) > 0`).

**Comportamento esperado.**

| t | Evento |
|---|---|
| 0–2 s | Requisições em voo para `ocs-0` terminam em `result="timeout"` no DRA |
| ≤ 12 s | `dra_upstream_up{upstream="ocs-0.ocs.lab"}` = 0, failover registrado, `DRAUpstreamDown` (ticket) entra em pending; com `for: 5m` não chega a disparar numa partição de 3 min (estenda para 6 min se quiser validar o roteamento do ticket) |
| 12 s–3 min | Sessões novas só em `ocs-1`/`ocs-2`; `3002` para as sessões do `ocs-0` |
| ~60 s | Do lado do `ocs-0` (Tw 30 s, DWAs perdidos) `ocs_diameter_peers_connected` cai a 0. `OCSDiameterPeersMissing` **não** dispara: a regra é por job (nenhuma instância com peer) e `ocs-1`/`ocs-2` seguem conectados |
| 3 min | Partição removida; CER/CEA; anel completo; `dra_upstream_up` = 1 |
| ~10 min | `ocs_reservations_expired_total` do `ocs-0` sobe (Validity-Time 600 s); `OCSReservationExpirySpike` pode abrir ticket; `ocs_active_reservations` do `ocs-0` volta à linha de base |

**Impacto em SLO.** Os `3002` são gerados pelo DRA e **nunca chegam ao OCS**: o SLI de
disponibilidade calculado de `ocs_diameter_requests_total` fica limpo enquanto o cliente vê
~25 % de erro. Na borda, a 500 CCR/s: `0,25 × 500 × 192 s` ≈ 24 mil respostas ruins ≈ 3,7 % do
budget mensal (teto). Na borda o burn rate passa de 14,4 nas janelas de 5 min e 1 h, mas
`OCSAvailabilityBudgetBurnFast` é calculado de `ocs_diameter_requests_total` e **não**
pagina: durante 3 min, ~25 % dos clientes recebem erro e o único sinal é o ticket
`DRAUpstreamDown` (se durar mais de 5 min). É o achado esperado do game day; item de ação: SLI
de disponibilidade na borda (`dra_requests_total{result!="routed"}`) no mesmo esquema de
multiwindow/multi-burn-rate. Segundo aprendizado: com
CCFH = CONTINUE no PGW, sessões que recebem `3002` seguem sem controle de crédito; esse uso
não aparece em nenhuma métrica do OCS (`ocs_overusage_units_total` inclusive) e é risco de
receita que só a conciliação com o CDR do PGW detecta.

## Como rodar o game day

### Papéis

- **Facilitador:** dono do go/no-go e da decisão de abortar.
- **Operador:** aplica e remove os manifestos, executa os comandos.
- **Observador:** acompanha os painéis e as consultas do estado estável, anuncia desvios.
- **Escriba:** registra a linha do tempo (horário de injeção, detecção, alertas, recuperação).

### Antes (T−30 min)

```bash
export PROM=http://prometheus.monitoring.svc:9090

scripts/k8s-triage.sh ocs                        # precisa sair 0
ocs-slo gate --prometheus "$PROM" --min-budget 0.5   # não gasta budget que já está curto
kubectl -n chaos-mesh get pods                   # controller e chaos-daemon Running

# Carga sintética contínua a partir de um cliente admitido pelo DRA
# (host em dra.clientCidrs ou pod em namespace liberado em dra.networkPolicy.extraClientPeers)
while true; do
  ocs-loadgen --target <endereço do NLB ou ocs-dra.ocs.svc.cluster.local>:3868 \
    --sessions 2000 --concurrency 50 --connections 4 --updates 3 --sms-ratio 0.2 --json
done >> loadgen-$(date +%F).jsonl
```

Go/no-go: estado estável dentro dos limites por 10 min seguidos, alertas roteados para o
canal do game day (não silenciar: disparar é parte da hipótese), ninguém fazendo deploy no
cluster.

### Durante (por experimento)

1. Anunciar e anotar `T0`. Linha de base de 10 min já registrada.
2. `kubectl apply -f deploy/chaos/<arquivo>.yaml`
3. Observador lê a tabela de comportamento esperado em voz alta e confere cada linha.
4. Ao fim da duração (o Chaos Mesh reverte sozinho), confirmar com
   `kubectl -n ocs get podchaos,networkchaos,stresschaos` e remover:
   `kubectl delete -f deploy/chaos/<arquivo>.yaml`.
5. Recuperação: 10 min até o estado estável voltar; só então o próximo experimento.

### Abortar

```bash
kubectl delete -f deploy/chaos/<arquivo>.yaml          # reverte tc/iptables/stress-ng
# ou pausar mantendo o objeto para análise:
kubectl -n ocs annotate networkchaos dra-to-ocs-0-partition experiment.chaos-mesh.org/pause=true
# último recurso se o DRA não se recuperar:
kubectl -n ocs rollout restart deployment/ocs-dra
```

### Depois

```bash
scripts/k8s-triage.sh ocs
# Conciliação CDR × ledger em cada pod (saída 1 = divergência)
for p in $(kubectl -n ocs get pod -l app.kubernetes.io/component=ocs -o name); do
  kubectl -n ocs exec "$p" -- ocs-ra --cdr-dir var/cdr --ledger-dir var/ledger --json
done
ocs-slo report --prometheus "$PROM"                     # budget consumido no game day
```

Registro por experimento: hipótese × observado, tempo até detectar (alerta e métrica), tempo
até recuperar, alertas esperados que não dispararam e alertas que dispararam sem estar
previstos, budget consumido (OCS e borda) e itens de ação com dono e prazo. Divergência no
`ocs-ra` ou alerta esperado que não disparou é achado de severidade alta, mesmo com o sistema
tendo se recuperado sozinho.
