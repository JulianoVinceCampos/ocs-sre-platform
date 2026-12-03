# Postmortem: perda de um pod OCS sob carga (GAME DAY SIMULADO)

> **Este documento registra um game day executado no laboratório deste repositório. Não é
> um incidente real e não envolve tráfego de assinantes.** A carga foi gerada pelo
> `ocs-loadgen`; todos os números são medições de laboratório e só valem para a configuração
> descrita na seção 2.

| Campo | Valor |
|---|---|
| Data do experimento | 2026-10-15 |
| Severidade equivalente | SEV4 (game day; sem impacto real) |
| Estado | Publicado em 2026-10-20 |
| Incident Commander | SRE de charging (condutor do game day) |
| Participantes | SRE de charging, time de charging, DBA, observador de revenue assurance |
| Tipo | Game day (laboratório) |

## 1. Resumo

Matamos o pod `ocs-1` (PodChaos `pod-kill`, sem período de graça) com o laboratório a cerca
de 510 TPS. O DRA percebeu a queda da conexão em menos de 50 ms, reenviou com flag T o único
CCR-I em voo e respondeu 3002 a 79 CCR-U/CCR-T de 43 sessões presas a `ocs-1` por
Destination-Host. O StatefulSet recriou `ocs-1` com a mesma identidade Diameter e os dois
DRAs reconectaram em 28 s, sem ação humana. O custo para o orçamento foi pequeno (0,012 % do
orçamento mensal de disponibilidade), mas o experimento revelou problemas que valem mais que
o número: o SLI oficial não viu nenhuma das 79 falhas; recuperar o pod rápido não salva
nenhuma sessão; 44 reservas órfãs prenderam saldo por 630 s; o retry com flag T entre pods
gerou uma reserva duplicada; e nem o alerta de upstream nem a conciliação de receita
enxergam esse tipo de perda.

## 2. Configuração do laboratório

| Item | Valor |
|---|---|
| Cluster | Kubernetes de laboratório, 3 nós de trabalho, namespace `ocs` |
| OCS | StatefulSet `ocs`, 3 réplicas (`ocs-0`, `ocs-1`, `ocs-2`), `OCS_STORE=oracle`, PVC por pod em `/app/var` |
| Oracle | Oracle Database Free, schema de `db/oracle/schema/`, 1.000 assinantes sintéticos (`5511991000000 + i`, 500 MiB no RG 100 e R$ 20,00) |
| DRA | Deployment `ocs-dra`, 2 réplicas, `DRA_UPSTREAM_DNS=ocs-headless.ocs.svc.cluster.local:3868`, `DRA_DISCOVERY_INTERVAL=10`, `DRA_REQUEST_TIMEOUT=2.0`, `DRA_WATCHDOG_INTERVAL=6`. Sem Destination-Host, roteia por rendezvous sobre o assinante (Subscription-Id), com Session-Id como alternativa |
| Parâmetros do OCS | `OCS_VALIDITY_TIME=600`, carência de reserva de 30 s, `OCS_DRAIN_SECONDS=10` (não exercitado: `pod-kill` não drena) |
| Carga | 2 pods de `ocs-loadgen` no namespace `loadgen` (admitido pela NetworkPolicy do DRA via `dra.networkPolicy.extraClientPeers`), cada um com `--concurrency 100 --connections 2 --updates 3 --usage-bytes 200000 --sms-ratio 0.2 --subscribers 1000` contra `ocs-dra.ocs.svc.cluster.local:3868` |
| Taxa medida | 510 TPS no DRA (`sum(rate(dra_requests_total[1m]))`), cerca de 170 TPS por pod OCS |
| Perfil das sessões | O gerador escolhe RG 100 (3 em 4 sessões) ou RG 101, faz CCR-I, até 3 CCR-U e CCR-T em sequência e fixa Destination-Host no Origin-Host do CCA-I. Sessões duram cerca de 1,7 s; cerca de 200 abertas ao mesmo tempo |

Comando de cada gerador de carga (o primeiro com captura):

```bash
ocs-loadgen --target ocs-dra.ocs.svc.cluster.local:3868 --sessions 400000 --concurrency 100 \
  --connections 2 --updates 3 --usage-bytes 200000 --sms-ratio 0.2 \
  --msisdn-start 5511991000000 --subscribers 1000 --pcap /app/var/gameday-1015.pcap --json
```

## 3. Hipótese e critérios de aborto

Hipótese escrita antes do experimento:

1. O DRA detecta a perda em menos de 1 s (o kernel fecha o socket e envia FIN).
2. CCR-I e CCR-EVENT em voo são reenviados com flag T para outro pod e respondidos 2001.
3. CCR-U/CCR-T com Destination-Host `ocs-1.ocs.lab` recebem 3002.
4. `ocs-1` volta e é reconectado pelos dois DRAs em menos de 60 s.
5. As reservas das sessões de `ocs-1` voltam ao saldo em Validity-Time + carência (630 s).
6. O SLO consome menos de 0,1 % do orçamento mensal.
7. Os dois pods restantes absorvem a carga com p99 abaixo de 50 ms.

Critérios de aborto (`kubectl -n ocs delete podchaos ocs-pod-kill` e parar a carga): fração de
falhas no DRA acima de 5 % por 2 min, ou `ocs-1` sem ficar Ready em 5 min, ou qualquer
violação do CHECK de `balance_bucket` no Oracle. Nenhum foi atingido.

## 4. Impacto (medições de laboratório)

| Dimensão | Valor | Como foi medido |
|---|---|---|
| Indisponibilidade de `ocs-1` | 28 s (queda até o segundo DRA reconectar) | Logs `peer.disconnected` / `peer.connected` dos DRAs, `dra_upstream_up` |
| Respostas 3002 entregues ao gerador | 79, todas em 1,9 s: 2 CCR-U em voo (`result="error"`) e 77 requisições para um upstream conhecido e fora (`result="no_upstream"`) | `sum by (result) (increase(dra_requests_total{result!="routed"}[5m]))`, captura |
| Sessões afetadas | 43: 36 falharam no CCR-U (e o CCR-T seguinte também recebeu 3002), 7 falharam no CCR-T | Captura, por `diameter.Session-Id` |
| CCRs ruins no SLI do OCS | **0** | `increase(ocs_diameter_requests_total{command="CCR", result_code=~"3[0-9]{3}\|5012\|5031"}[30m])` |
| Reenvio com flag T | 1 CCR-I, respondido 2001 por `ocs-2` | `increase(dra_failovers_total[5m])`, log `event=dra.failover`, filtro `diameter.flags.T == 1` |
| Latência nos pods restantes | p99 de 19 ms para 41 ms; fração ≤ 50 ms de 99,7 % para 98,6 % durante 28 s | `namespace_job_instance:ocs_ccr_duration_seconds:p99_rate5m`, bucket `le="0.05"` por `instance` |
| Orçamento de disponibilidade | 79 / 648.000 = **0,012 %** do mês, pela visão do DRA | `docs/sre/slo-policy.md`, seção 4.2 |
| Orçamento de latência | Cerca de 157 CCRs lentos extras = 0,0012 % do mês | Idem |
| Reservas órfãs | 44 (43 das sessões perdidas + 1 duplicada), de 44 assinantes: 33 em franquia do RG 100 (330 MiB) e 11 em dinheiro do RG 101 (R$ 4,40), presas de 628 a 658 s | `stale_reservations.sql`, ledger `reason='EXPIRY'` |
| Conciliação | `ocs-ra` saiu 0. As 8 sessões do RG 101 com débito antes da queda aparecem só em `ledger_only_count`; as do RG 100 (franquia) não aparecem, porque a conciliação é monetária | `ocs-ra --cdr-dir ra/cdr --ledger-dir ra/ledger --json` com os CDRs dos três pods e o ledger exportado da tabela `ledger` (store `oracle`; procedimento em `docs/runbooks/README.md`) |
| Comportamento esperado em campo | CCFH `TERMINATE`: uma sessão derrubada por sessão aberta no pod. CCFH `CONTINUE`: uso sem tarifação até o fim da sessão | Análise (seção 7) |

## 5. Linha do tempo (UTC, 2026-10-15)

| Horário | Evento | Fonte |
|---|---|---|
| 13:45 | Início da carga; 510 TPS estáveis às 13:47 | `sum(rate(dra_requests_total[1m]))` |
| 13:47 a 14:17 | Linha de base: p99 OCS 19 ms, p99 DRA 27 ms, zero CCRs ruins, `sum(ocs_active_sessions)` ≈ 160 | Prometheus |
| 14:19 | Hipótese e critérios de aborto lidos em voz alta e registrados | Escriba |
| 14:20:00.000 | **T0**: PodChaos `pod-kill` aplicado em `ocs-1` | `kubectl -n ocs get podchaos` |
| 14:20:00.038 | Os dois DRAs registram `event=peer.disconnected` para `ocs-1.ocs.lab` | Logs dos DRAs |
| 14:20:00.041 | 3 requisições em voo em `ocs-1`: o CCR-I (sem Destination-Host) é reenviado com flag T para `ocs-2` (`event=dra.failover`) e respondido 2001; os 2 CCR-U, presos por Destination-Host, recebem 3002 | Logs, captura |
| 14:20:00 a 14:20:01.9 | Mais 77 respostas 3002 (`no_upstream`): os CCR-U e CCR-T restantes das 43 sessões. Os assinantes de `ocs-1` passam a ser distribuídos entre `ocs-0` e `ocs-2` | `dra_requests_total`, captura |
| 14:20:01 | StatefulSet cria o novo `ocs-1` | `kubectl -n ocs get events` |
| 14:20:04 e 14:20:08 | Descoberta dos DRAs A e B: o IP antigo saiu do DNS do headless; o upstream é removido e a série `dra_upstream_up{upstream="ocs-1.ocs.lab"}` some | Prometheus, `src/ocs/dra/proxy.py` |
| 14:20:19 | Novo `ocs-1` Ready (`/readyz` 200); entra no DNS do Service headless | `kubectl -n ocs get pods -w` |
| 14:20:24 | DRA A descobre e conecta o novo `ocs-1` (CER/CEA 2001); `event=peer.connected` | Logs |
| 14:20:28 | DRA B conecta. Fim do impacto | Logs, Prometheus |
| 14:23 | Distribuição volta a cerca de 170 TPS por pod | `sum by (instance) (rate(ocs_diameter_requests_total{command="CCR"}[1m]))` |
| 14:30:28 a 14:30:58 | 44 reservas órfãs vencem (criação + 600 s + 30 s) e são devolvidas: 39 pelos sweepers dos OCS (`ocs_reservations_expired_total` +39, `event=reservation.expired` com `count`), 5 pelo job `abmf_pkg.expire_reservations` | Prometheus, logs, Oracle |
| 14:31:10 | `stale_reservations.sql`: nenhuma reserva `ACTIVE` vencida | `ocs-oracle-doctor` |
| 14:40 | Fim da carga | |
| 14:45 | `ocs-ra` sai 0; `ledger_only_count` = 8, todas de `ocs-1` | `ocs-ra --json` |

## 6. Detecção

Nenhum alerta disparou. Para um evento auto-curado de 28 s isso é aceitável, mas os motivos
não são todos bons:

- `OCSAvailabilityBudgetBurnFast`: certo não disparar (79 falhas em 5 min a 510 TPS são 0,052 %,
  abaixo do limiar de 0,72 %). Mas **o SLI oficial teria dito zero mesmo que o evento fosse
  100 vezes maior**: as falhas nasceram no DRA, e o OCS morto não conta nada.
- `DRAUpstreamDown`: não disparou porque **não pode** disparar para pod removido. Na
  descoberta seguinte (até 10 s), o IP sai do DNS e a série `dra_upstream_up` é apagada, não
  zerada; a condição `== 0 for: 5m` nunca se completa. O alerta só cobre o upstream que
  continua no DNS com a conexão caída (partição, CER recusado).
- `OCSNotReady`: exige 5 min; o pod voltou em 19 s.
- `OCSReservationExpirySpike`: 44 expirações contra cerca de 85.500 CCR-I em 15 min são
  0,05 %; a regra pede 5 %.

Só `dra_requests_total{result=~"no_upstream|error"}` e os logs `peer.disconnected` mostraram
o evento.

## 7. Fatores contribuintes (achados)

| # | Achado | Evidência | Categoria |
|---|---|---|---|
| A1 | O SLI de disponibilidade é medido só no OCS; falhas geradas pelo DRA (3002 por `no_upstream`, `timeout`, `error`) ficam fora | 0 CCRs ruins no SLI contra 79 respostas 3002 na captura | Observabilidade |
| A2 | **Recuperar o pod rápido não salva sessão nenhuma.** O estado da sessão vive na memória do pod e o PCEF fixa Destination-Host. Com o upstream conhecido e fora, o DRA responde 3002. Depois que a descoberta remove o IP antigo, `ocs-1.ocs.lab` passa a ser desconhecido e o DRA roteia pelo assinante para um OCS sobrevivente, que responde DIAMETER_UNKNOWN_SESSION_ID (5002). Com o novo `ocs-1` conectado, o mesmo 5002 vem dele. O SLI conta 5002 como bom | As sessões do gerador duram 1,7 s, por isso tudo aconteceu em 2 s e só apareceu 3002. Em campo, com CCR-U a cada Validity-Time (600 s), as falhas se espalham por 10 min, atingem todas as sessões do pod e chegam, na maioria, como 5002 | Arquitetura |
| A3 | Reserva órfã prende saldo por Validity-Time + carência mesmo quando já se sabe que o nó morreu. A tabela `reservation` não tem coluna de nó, então o `ocs-1` reiniciado não consegue liberar as reservas da sua encarnação anterior | 330 MiB e R$ 4,40 presos por até 658 s; `ocs-1` estava Ready em 19 s | Arquitetura / dados |
| A4 | O retry com flag T de um CCR-I entre pods gerou reserva duplicada. A detecção de duplicata (Session-Id + CC-Request-Number) mora na memória do pod que morreu; `ocs-2` não tinha como saber. O DRA já não reenvia em timeout ("o primeiro nó pode ter cobrado"), mas a perda de conexão tem a mesma incerteza. Com CCR-EVENT (SMS), o efeito seria débito em dobro | `ocs_duplicate_requests_total` ficou em 0; 1 assinante com 2 reservas no Oracle, uma criada por `ocs-1` antes de morrer | Arquitetura |
| A5 | A perda de sessões com o nó é invisível para a conciliação: `ledger_only` (débito sem CDR) não muda o código de saída do `ocs-ra`, porque também representa sessão ainda aberta, e o uso de franquia não é conciliado | `ocs-ra` saiu 0; 8 sessões em `ledger_only`; 33 sessões de RG 100 fora do relatório | Processo / dados |
| A6 | `DRAUpstreamDown` não cobre perda de pod (série removida na descoberta) | Seção 6 | Observabilidade |
| A7 | O `pod-kill` é o caso fácil: o kernel fecha o socket e o DRA sabe em milissegundos. Perda sem FIN (partição de rede, nó congelado) depende do watchdog: 2 a 3 × Tw, ou seja, 12 a 18 s com `DRA_WATCHDOG_INTERVAL=6`, com cada requisição esperando `DRA_REQUEST_TIMEOUT=2.0` s e sem reenvio (timeout não é reenviado) | Não testado. Estimativa: cerca de 170 TPS presos a um pod × 15 s ≈ 2.500 respostas 3002, cerca de 0,4 % do orçamento mensal por evento, 30 vezes o custo medido hoje, e invisível também no SLI de latência | Não testado |

Risco inferido e não observado (o gerador não exercita): com dois DRAs, há alguns segundos
em que um já reconectou ao novo `ocs-1` e o outro ainda não. Um PCEF que manda o CCR-I por
um DRA e o CCR-U pelo outro recebe 3002 nessa janela.

## 8. O que funcionou

- Detecção da queda pelo DRA em 38 ms e reenvio correto, com flag T, do CCR-I em voo.
- Rendezvous moveu apenas os assinantes de `ocs-1`; `ocs-0` e `ocs-2` não perderam nenhuma
  sessão.
- StatefulSet recriou `ocs-1` com a mesma identidade (`ocs-1.ocs.lab`) e o mesmo PVC, e os
  DRAs reconectaram sozinhos, sem ninguém tocar no cluster.
- Capacidade N+1 confirmada: dois pods seguraram 510 TPS com p99 de 41 ms.
- Nenhum saldo vazou: as 44 reservas voltaram, cada alocação com sua linha `EXPIRY` no
  ledger, e o CHECK de `balance_bucket` nunca foi violado.
- Critérios de aborto definidos antes, e o escriba registrou T0 com precisão de
  milissegundos a partir do log do DRA.

## 9. Onde tivemos sorte

- As sessões do gerador de carga duram 1,7 s, então todo o dano apareceu em 2 s, como 3002, e
  foi fácil de contar. Em campo, o mesmo evento seria uma cauda de 10 min de sessões caindo
  uma a uma, quase todas como 5002.
- Os assinantes sintéticos têm 500 MiB de franquia e R$ 20,00; 10 MiB presos não causaram
  4012. Um assinante como o `5511990000002` (R$ 0,50) teria ficado sem saldo utilizável por
  10 min.
- O único reenvio com flag T foi de CCR-I. Um CCR-EVENT no mesmo lugar teria cobrado o SMS
  duas vezes.

## 10. Ações

| # | Ação | Tipo | Prioridade | Dono | Prazo |
|---|---|---|---|---|---|
| 1 | SLI de disponibilidade de borda em `config/slo.toml` e nos alertas de burn rate: CCRs ruins no OCS + `dra_requests_total{result=~"no_upstream\|timeout\|error\|loop"}`, sobre o total do DRA | Detectar | P1 | SRE de charging | 2026-11-14 |
| 2 | Decidir em ADR como contar 5002 no SLI (ruim sempre, ou ruim quando a sessão existia antes de um restart) | Detectar | P1 | SRE de charging + time de charging | 2026-11-14 |
| 3 | Coluna de nó em `reservation` (contrato em `interfaces.md`, schema e store) e liberação, no boot do `ocs-N`, das reservas `ACTIVE` da encarnação anterior | Mitigar | P1 | Time de charging + DBA | 2026-11-14 |
| 4 | Detecção de duplicata entre pods para CCR-I e CCR-EVENT: chave única persistida (Session-Id, CC-Request-Number) no Oracle antes de reservar ou debitar | Prevenir | P1 | Time de charging | 2026-11-14 |
| 5 | `ocs-ra`: tratar `ledger_only` mais antigo que 2 × Validity-Time + carência (1.230 s, o tempo de inatividade que encerra a sessão) como CDR perdido, com código de saída próprio; incluir uso de franquia | Detectar | P1 | Time de charging + revenue assurance | 2026-11-14 |
| 6 | Alerta de perda de upstream que sobreviva à remoção da série: queda brusca de `count by (instance) (dra_upstream_up)` ou `increase(dra_requests_total{result="no_upstream"}[5m]) > 0` como ticket | Detectar | P2 | SRE de charging | 2027-01-13 |
| 7 | Game day 2: partição de rede DRA ↔ `ocs-0` (`deploy/chaos/network-partition-dra-to-ocs-0.yaml`), medindo detecção por watchdog e custo em 3002; decidir com dados se `DRA_WATCHDOG_INTERVAL` cai de 6 para 3 s | Detectar | P1 | SRE de charging | 2026-11-12 |
| 8 | ADR: estado de sessão (SBCF) fora da memória do pod, para que qualquer OCS atenda qualquer sessão e o DRA possa reencaminhar em vez de responder 3002 | Prevenir | P2 | Arquitetura de charging | 2027-01-13 |
| 9 | `diameter-peer-down.md` e `ocs-slo-burn.md` passam a mandar comparar a visão do OCS com a do DRA nos primeiros 5 min | Processo | P1 | SRE de charging | Feito em 2026-10-20 |

## 11. Comandos e consultas usados

```bash
kubectl -n ocs get pods -l app.kubernetes.io/component=ocs -o wide -w
kubectl -n ocs logs -l app.kubernetes.io/component=dra --since=15m --tail=-1 \
  | jq -cR 'fromjson? | select(.event=="peer.disconnected" or .event=="peer.connected" or .event=="dra.failover")'
kubectl -n ocs logs -l app.kubernetes.io/component=ocs --since=30m --tail=-1 --max-log-requests=10 \
  | jq -sR '[split("\n")[] | fromjson? | select(.event=="reservation.expired") | .count] | add'
ocs-pcap gameday-1015.pcap --top 5 --slow-ms 50
ocs-oracle-doctor --dsn "$OCS_ORACLE_DSN" --user "$OCS_ORACLE_USER" --password-env OCS_ORACLE_PASSWORD --out doctor-1431.md
# CDRs dos três pods em ra/cdr e ledger exportado do Oracle em ra/ledger (docs/runbooks/README.md)
ocs-ra --cdr-dir ra/cdr --ledger-dir ra/ledger --json
ocs-slo report --prometheus "$PROM" --json
```

Filtros de Wireshark: `diameter.cmd.code == 272 && diameter.Result-Code == 3002`,
`diameter.flags.T == 1`, `diameter.Destination-Host == "ocs-1.ocs.lab"`.

```promql
dra_upstream_up{upstream="ocs-1.ocs.lab"}
sum by (result) (increase(dra_requests_total[5m]))
increase(dra_failovers_total[5m])
namespace_job_instance:ocs_ccr_duration_seconds:p99_rate5m
sum(rate(ocs_diameter_requests_total{command="CCR"}[1m])) by (instance)
increase(ocs_reservations_expired_total[15m])
```

Referências: `docs/sre/slo-policy.md` (seções 2.4 e 4), `docs/runbooks/diameter-peer-down.md`,
`docs/runbooks/reservation-leak.md`, `deploy/chaos/`, `src/ocs/dra/proxy.py`.
