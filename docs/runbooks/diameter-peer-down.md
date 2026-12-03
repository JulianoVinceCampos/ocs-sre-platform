# Runbook: peer Diameter fora (DRA ↔ OCS)

## Alertas

| Alerta | Severidade | Condição (resumo de `prometheus-rules.yaml`) |
|---|---|---|
| `DRANoUpstreamAvailable` | page | Um DRA com todos os upstreams em `dra_upstream_up == 0`, ou nenhum upstream descoberto, por 1 min |
| `OCSDiameterPeersMissing` | page | Existem OCS prontos, mas a soma de `ocs_diameter_peers_connected` é 0, por 3 min. Inibido enquanto `DRANoUpstreamAvailable` dispara |
| `DRAEdgeAvailabilityBurnFast` | page | Falhas geradas no próprio DRA (`dra_requests_total{result=~"no_upstream\|loop\|timeout\|error"}`) queimando o orçamento de 99,95 % a 14,4× em 1 h e em 5 min, por 2 min |
| `DRAUpstreamDown` | ticket | Um upstream (`upstream="ocs-N.ocs.lab"`) marcado fora por um DRA por 5 min. Inibido por `DRANoUpstreamAvailable` |

Limite de `DRAUpstreamDown`: o DRA descobre os OCS pelo DNS do Service headless a cada
`DRA_DISCOVERY_INTERVAL` (10 s). Um pod que sai do DNS (deletado, NotReady) é removido do
DRA e a série `dra_upstream_up` daquele upstream **some**, em vez de ficar em 0. O alerta só
cobre o upstream que continua no DNS com a conexão caída: partição de rede, CER recusado,
processo Diameter travado com `/readyz` ainda 200. Perda de pod aparece em
`dra_requests_total{result="no_upstream"}`, em `OCSNotReady` e, se os 3002 forem muitos, em
`DRAEdgeAvailabilityBurnFast`.

`DRAEdgeAvailabilityBurnFast` sozinho (sem os outros três) costuma ser um único upstream
lento (`result="timeout"`) ou laço de roteamento (`result="loop"`, 3005: Route-Record com a
identidade do próprio DRA, quase sempre configuração de peers ou realm). A consulta 2 separa
os casos.

## Impacto

| Situação | Cliente | Receita |
|---|---|---|
| Todos os DRAs sem upstream, ou nenhum OCS com peer | Todo CCR recebe 3002 ou expira no cliente. Com CCFH `TERMINATE`, todas as sessões de dados e chamadas VoLTE caem. **SEV1** | Com `CONTINUE`, todo o tráfego passa sem cobrança. **SEV1** |
| Um DRA sem upstream | Clientes conectados àquele DRA (`dra_client_connections`) recebem 3002; PCEFs com peer alternativo migram para o outro DRA | Proporcional aos clientes daquele DRA |
| Um upstream fora | Sessões presas a ele por Destination-Host recebem 3002; os assinantes daquele pod passam a ser distribuídos (rendezvous sobre o assinante) entre os outros | Proporcional às sessões daquele pod |

Lição do game day (`docs/sre/postmortems/2026-10-15-gameday-ocs-pod-loss.md`): **toda sessão
que estava no pod perdido está perdida**, volte ele em 20 s ou em 20 min. O estado da sessão
vive em memória. Enquanto o DRA conhece o upstream, o CCR-U recebe 3002; depois que a
descoberta o remove, o Destination-Host passa a ser desconhecido, o DRA roteia pelo
assinante para outro OCS e a resposta é DIAMETER_UNKNOWN_SESSION_ID (5002); o pod recriado
também responde 5002. Recuperar rápido protege as sessões novas, não as antigas.

Ponto cego: essas falhas nascem no DRA e **não aparecem** no SLI de disponibilidade do OCS.
O SLI de borda (`dra-sli.rules`, alerta `DRAEdgeAvailabilityBurnFast`) cobre a página, mas
o relatório de orçamento do `ocs-slo` ainda não as soma (`docs/sre/slo-policy.md`, seção 2.4).

## Primeiros 5 minutos

- [ ] Escopo: todos os DRAs ou um? Todos os upstreams ou um? (consultas 1 e 2)
- [ ] Os clientes estão conectados ao DRA? `dra_client_connections` em 0 significa que o
      problema está antes do DRA (NLB, rede do core, PCEF): vá para `network-triage.md`.
- [ ] Estado dos pods e do Service headless (comandos abaixo). Pod reiniciando sozinho:
      acompanhe, não mexa.
- [ ] Mudança recente: NetworkPolicy, chart, rede (security groups), CoreDNS.
- [ ] `ocs-netprobe` de dentro de um DRA até o OCS afetado; o código de saída diz a camada.

## Diagnóstico

### PromQL

```promql
# 1. upstreams vistos por cada DRA
dra_upstream_up
sum by (instance) (dra_upstream_up) / count by (instance) (dra_upstream_up)

# 2. o que o DRA está fazendo com as requisições
sum by (instance, result) (rate(dra_requests_total[5m]))
increase(dra_failovers_total[15m])

# 3. clientes no DRA e peers no OCS
dra_client_connections
ocs_diameter_peers_connected
ocs_ready

# 4. alvo de métricas fora (pod morto ou porta de admin travada)
up == 0
```

Leitura rápida:

| `dra_upstream_up` | `ocs_ready` | Provável |
|---|---|---|
| 0 por alguns segundos e depois série ausente para `ocs-1.ocs.lab` | 0 ou ausente em `ocs-1` | Pod morto, reiniciando ou NotReady: saiu do DNS do headless (`ocs-slo-burn.md`, seção `OCSNotReady`) |
| 0 em todos os DRAs para `ocs-1.ocs.lab` | 1 em `ocs-1` | Pod pronto mas inalcançável na 3868: NetworkPolicy, processo Diameter travado |
| 0 em um DRA, 1 no outro | 1 | Caminho de rede daquele DRA (nó, CNI, conntrack) ou DRA travado |
| 0 para todos os upstreams | 1 em todos | Política de rede entre DRA e OCS, ou CER recusado depois de mudança de identidade/realm |
| Nenhuma série em um DRA | qualquer | DRA não descobriu nenhum OCS: DNS do Service headless vazio (nenhum pod Ready). Falha de DNS não esvazia a lista: o DRA mantém os últimos upstreams conhecidos |

### Logs

```bash
# eventos de peer nos DRAs: quem caiu, quando e por quê (campo reason: fechamento remoto,
# DPR recebido ou watchdog sem DWA)
kubectl -n ocs logs -l app.kubernetes.io/component=dra --since=30m --tail=-1 \
  | jq -cR 'fromjson? | select(.event=="peer.disconnected" or .event=="peer.connected" or .event=="dra.failover")
            | {ts, node, event, peer, reason, from, to}'

# encerramentos planejados no OCS (rollout, eviction, drain de nó)
kubectl -n ocs logs -l app.kubernetes.io/component=ocs --since=30m --tail=-1 --max-log-requests=10 \
  | jq -cR 'fromjson? | select(.event=="shutdown.drain" or .event=="peer.disconnected")'
```

| Motivo da desconexão | Significado | Próximo passo |
|---|---|---|
| DPR recebido | Encerramento gracioso do OCS | `kubectl -n ocs get events`: rollout, eviction, drain de nó. Esperado se planejado |
| Fechamento remoto (FIN/RST) | Processo morreu ou reiniciou | `kubectl -n ocs describe pod ocs-1`: `Last State`, `OOMKilled`, contagem de restarts |
| Watchdog sem DWA | Peer mudo: partição de rede, processo congelado, nó NotReady | Detectado em 2 a 3 × Tw (12 a 18 s com `DRA_WATCHDOG_INTERVAL=6`). `network-triage.md` |
| Nunca conectou | Descoberta vazia ou CER recusado | DNS do headless (abaixo) e `ocs-netprobe` (saída 5 = CER) |

### Comandos

```bash
scripts/k8s-triage.sh ocs
kubectl -n ocs get pods -l app.kubernetes.io/component=ocs -o wide
kubectl -n ocs get endpointslices -l kubernetes.io/service-name=ocs-headless -o wide
kubectl -n ocs get networkpolicy
kubectl -n ocs get events --sort-by=.lastTimestamp | tail -30

# a partir de um DRA: o que o DNS do headless devolve (só pods Ready aparecem)
DRA=$(kubectl -n ocs get pods -l app.kubernetes.io/component=dra -o name | head -1)
kubectl -n ocs exec "$DRA" -- python -c \
  "import socket; print(sorted({a[4][0] for a in socket.getaddrinfo('ocs-headless.ocs.svc.cluster.local', 3868, proto=socket.IPPROTO_TCP)}))"

# a partir de um DRA: L3/L4/L7 até o OCS afetado; o código de saída decide o próximo passo
kubectl -n ocs exec "$DRA" -- ocs-netprobe ocs-1.ocs-headless.ocs.svc.cluster.local:3868 --count 3 --timeout 3 --json
echo "saida=$?"
```

Códigos de saída do `ocs-netprobe`: 0 ok, 2 DNS, 3 TCP recusado (RST), 4 TCP timeout
(filtrado), 5 CER falhou, 6 DWR sem resposta. O que fazer com cada um está em
`network-triage.md`, seção 2.

Se `ocs-netprobe` sai 0 a partir do DRA mas o DRA continua marcando o upstream como fora, o
problema está no próprio DRA (conexão antiga presa, laço de descoberta parado): compare com
o outro DRA.

## Mitigação (do menor para o maior risco)

| # | Ação | Quando | Custo e risco |
|---|---|---|---|
| 1 | Esperar a autorrecuperação | Pod recriado pelo StatefulSet; no laboratório leva cerca de 30 s até os dois DRAs reconectarem | Nenhum adicional; as sessões do pod já estão perdidas |
| 2 | Reverter a mudança de NetworkPolicy ou de security group | Mudança recente cortou a 3868 entre DRA e OCS | Baixo. Reverter uma release que só mudou NetworkPolicy não reinicia pods; confira antes com `helm -n ocs get manifest ocs --revision <N>` |
| 3 | Reiniciar o DRA que diverge do outro: `kubectl -n ocs delete pod <pod-do-dra>` | Só um DRA vê o upstream fora e a rede responde (`ocs-netprobe` sai 0) | Clientes daquele DRA reconectam (timer Tc do PCEF, 30 s por padrão no RFC 6733) e usam o outro DRA enquanto isso. Sessões no OCS não são afetadas; requisições em voo naquele DRA, sim |
| 4 | Upstreams estáticos no DRA com IPs dos pods: `kubectl -n ocs set env deploy/ocs-dra DRA_UPSTREAMS=<ip-ocs-0>:3868,<ip-ocs-1>:3868,<ip-ocs-2>:3868` (somados aos do DNS) | DNS do cluster fora **e** DRA reiniciado nesse meio-tempo. Com o DRA de pé, falha de DNS não derruba nada: ele mantém a última lista conhecida | Reinicia os DRAs (rollout com surge). IP de pod muda a cada restart; o próximo `helm upgrade` desfaz a alteração. Reverter assim que o DNS voltar |
| 5 | Reiniciar o OCS pronto que recusa conexão ou CER | Pod Ready mas inalcançável sem causa de rede | Perde as sessões daquele pod |

Nunca configure duas réplicas com o mesmo `OCS_ORIGIN_HOST`: o OCS roda como StatefulSet
justamente para cada pod ter identidade própria. Identidade duplicada faz o DRA derrubar uma
das conexões e o upstream fica alternando entre conectado e desconectado.

## Escalonamento

| Situação | Quem |
|---|---|
| `DRANoUpstreamAvailable` em todos os DRAs ou `OCSDiameterPeersMissing` | IC imediato, SEV1; líder de SRE |
| `dra_client_connections` em 0 (problema antes do DRA) | Rede/NLB e time de core de pacotes |
| CER recusado após mudança de identidade, realm ou Application-Id | Time de charging; se cliente externo, time de core |
| Nó ou CNI | Time de plataforma |
| Componente de fornecedor | Matriz de `docs/sre/vendor-governance.md`, seção 7 |

## Verificação da recuperação

- [ ] `dra_upstream_up` igual a 1 para todos os upstreams em todos os DRAs, e a contagem de
      upstreams por DRA igual ao número de pods OCS prontos.
- [ ] `ocs_diameter_peers_connected` em cada OCS igual ao número de réplicas do DRA.
- [ ] `sum(rate(dra_requests_total{result!="routed"}[5m]))` igual a zero.
- [ ] Distribuição de carga voltando ao equilíbrio:
      `sum by (instance) (rate(ocs_diameter_requests_total{command="CCR"}[5m]))`.
- [ ] Efeitos residuais: reservas das sessões perdidas expiram em Validity-Time + 30 s
      (`reservation-leak.md`); sessões sem CDR aparecem no `ocs-ra` só em `ledger_only_count`
      (o código de saída continua 0; coleta em `README.md`, seção "Conciliação com `ocs-ra`").
- [ ] Registrar no incidente quantas respostas 3002 o DRA deu
      (`sum(increase(dra_requests_total{result!="routed"}[<duração>]))`): esse número não está
      no SLO oficial.
