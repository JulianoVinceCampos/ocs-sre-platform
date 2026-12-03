# Runbook: queima do orçamento de disponibilidade

## Alertas

| Alerta | Severidade | Condição (resumo de `prometheus-rules.yaml`) |
|---|---|---|
| `OCSAvailabilityBudgetBurnFast` | page | Erro > 0,72 % em 1 h e 5 min (14,4x), ou > 0,30 % em 6 h e 30 min (6x), por 2 min |
| `OCSAvailabilityBudgetBurnSlow` | ticket | Erro > 0,15 % em 1 d e 2 h (3x), ou > 0,05 % em 3 d e 6 h (1x), por 15 min |
| `OCSNotReady` | ticket | `ocs_ready == 0` ou alvo fora (`up == 0`) por 5 min |

Erro = CCR com `result_code=~"3[0-9]{3}|5012|5031"`. 4010 e 4012 são bons
(`docs/sre/slo-policy.md`, seção 2).

## Impacto

**Cliente.** Cada CCR ruim cai no Credit-Control-Failure-Handling do PCEF/SMF:

| Resposta | O que o PCEF costuma fazer | Efeito |
|---|---|---|
| 3002, 3004, timeout | Tenta servidor alternativo, se configurado; senão aplica o CCFH | `TERMINATE`: sessão de dados cai, chamada VoLTE (RG 300) não completa. `CONTINUE`: tráfego sem tarifação |
| 5012 | Falha permanente do comando; sessão ou serviço encerrado | Cliente sem serviço até nova tentativa |
| 5031 | Rating-Group bloqueado na sessão | Cliente sem aquele serviço (ex.: RG 101, redes sociais) |

**Receita.** Com `CONTINUE`, o uso passa sem cobrança enquanto durar o problema. Ordem de
grandeza da exposição, em R$ por minuto (mesma hora da semana anterior):

```promql
sum(rate(ocs_charged_amount_micros_total[30m] offset 1w)) * 60 / 1e6
```

Multiplique pela fração de CCRs ruins e pela duração.

**Orçamento.** A 14,4x, 2 % do orçamento mensal por hora; esgota em 50 h.

## Primeiros 5 minutos

- [ ] Reconhecer a página e abrir o canal do incidente com horário UTC.
- [ ] Taxa de erro atual e severidade: acima de 5 % é SEV1; entre 0,72 % e 5 %, SEV2
      (`transformation-playbook.md`, seção 8.2).
- [ ] Qual `result_code` domina e em quais pods (consultas 1 e 2 abaixo).
- [ ] Visão do DRA: as falhas estão nascendo no DRA (consulta 3)?
- [ ] 5012 dominando? Exceção interna aparece como `event=ccr.failed` nos logs: seção
      "Falha interna (exceção no processamento)".
- [ ] Houve mudança nas últimas 2 h? `helm -n ocs history ocs`, versão em produção
      (consulta 4), plano tarifário.
- [ ] Primeira mensagem de status: o que se sabe, o que está sendo feito, próxima
      atualização.

## Diagnóstico

### PromQL

```promql
# 1. composição dos erros por result_code e request_type
sum by (result_code, request_type) (
  rate(ocs_diameter_requests_total{command="CCR", result_code=~"3[0-9]{3}|5012|5031"}[5m])
)

# 2. taxa de erro por pod: um pod ou todos?
sum by (instance) (rate(ocs_diameter_requests_total{command="CCR", result_code=~"3[0-9]{3}|5012|5031"}[5m]))
/
sum by (instance) (rate(ocs_diameter_requests_total{command="CCR"}[5m]))

# 3. visão do DRA: requisições que não chegaram a um OCS (respondidas 3002 pelo DRA)
sum by (instance, result) (rate(dra_requests_total{result!="routed"}[5m]))
dra_upstream_up

# 4. versões em produção: rollout pela metade?
count by (version, store) (ocs_build_info)

# 5. taxa de erro e orçamento já calculados pelas recording rules
namespace_job:ocs_ccr_errors:ratio_rate5m
namespace_job:ocs_ccr_errors:ratio_rate1h
namespace_job:ocs_slo_availability:error_budget_remaining

# 6. pods prontos
ocs_ready
```

### Leitura por código

| Código dominante | Causa provável | Próximo passo |
|---|---|---|
| 5031 RATING_FAILED | O plano é validado no boot (todo serviço tem preço em toda zona × faixa), então 5031 em produção quase sempre é **Rating-Group desconhecido**: o core passou a mandar um RG que não está em `config/tariffs.toml` | Captura com `diameter.Result-Code == 5031` e leitura do `diameter.Rating-Group` no MSCC (o log `ccr.processed` não traz o RG); comparar com os RGs do plano; mudança recente no PCEF |
| 5012 UNABLE_TO_COMPLY | CCR fora de sequência ou inválido (cliente), falha injetada em game day ou exceção interna no processamento (store indisponível, conflito de concorrência que esgotou as tentativas, disco cheio), todos contados nesta métrica | `event=ccr.failed` nos logs separa a exceção interna: seção "Falha interna (exceção no processamento)" abaixo. Sem `ccr.failed`, captura e `ccr.processed` com `result_code` 5012 para o cliente |
| 3004 TOO_BUSY | Sobrecarga | `ocs-high-latency.md`; tráfego por pod (consulta 2 com `rate` sem filtro de erro) |
| 3001, 3007 | Cliente mandando comando ou Application-Id não suportado | Mudança no PCEF/SMF; captura (`network-triage.md`) |
| 3003 REALM_NOT_SERVED | Destination-Realm errado no cliente | Configuração do peer cliente |
| 3005 LOOP_DETECTED | Roteamento circular entre agentes Diameter | Configuração do DRA e de agentes intermediários |
| 3008, 3009 | Bits de cabeçalho ou de AVP inválidos: cliente com bug | Captura e chamado ao time de core |
| Nada no OCS, mas `dra_requests_total{result!="routed"}` alto | Falha antes do OCS: upstream ausente, timeout | `diameter-peer-down.md` |

### Logs

```bash
# CCRs ruins, agrupados por código, peer e tipo (com nível INFO, ccr.processed só registra
# respostas diferentes de 2001, que é exatamente o que interessa aqui)
kubectl -n ocs logs -l app.kubernetes.io/component=ocs --since=15m --tail=-1 --max-log-requests=10 \
  | jq -rR 'fromjson? | select(.event=="ccr.processed")
            | select((.result_code|tostring) | test("^(3[0-9]{3}|5012|5031)$"))
            | "\(.result_code) peer=\(.peer) \(.request_type)"' \
  | sort | uniq -c | sort -rn | head -20

# 5002 em alta logo após perda de pod: sessões antigas chegando a um OCS que não as conhece
# (conta como bom no SLI; ver docs/sre/slo-policy.md, seção 2.4)
kubectl -n ocs logs -l app.kubernetes.io/component=ocs --since=15m --tail=-1 --max-log-requests=10 \
  | jq -rR 'fromjson? | select(.event=="ccr.processed" and (.result_code|tostring)=="5002") | .node' | sort | uniq -c

# erros internos: "ccr failed" (event=ccr.failed, 5012 contado na métrica) e, raro,
# "request handler failed" (último recurso do peer, 5012 não contado)
kubectl -n ocs logs -l app.kubernetes.io/component=ocs --since=15m --tail=-1 --max-log-requests=10 \
  | jq -rR 'fromjson? | select(.level=="ERROR") | "\(.node) \(.msg) \((.exc // "") | split("\n") | map(select(length > 0)) | last)"' \
  | sort | uniq -c | sort -rn | head -20

# pods em drenagem
kubectl -n ocs logs -l app.kubernetes.io/component=ocs --since=30m --tail=-1 --max-log-requests=10 \
  | jq -cR 'fromjson? | select(.event=="shutdown.drain")'
```

### Comandos

```bash
scripts/k8s-triage.sh ocs
kubectl -n ocs get pods -l app.kubernetes.io/component=ocs -o wide
kubectl -n ocs get events --sort-by=.lastTimestamp | tail -30
helm -n ocs history ocs
kubectl -n ocs rollout status statefulset/ocs --timeout=10s
ocs-slo report --prometheus "$PROM" --json
```

### Falha interna (exceção no processamento)

Quando o processamento de um CCR levanta exceção, a aplicação Gy responde 5012
(`Error-Message` `internal error`), registra `msg="ccr failed"` com `event=ccr.failed`
(ERROR, `session_id`, `request_type`, traceback em `exc`) e conta a resposta em
`ocs_diameter_requests_total` com `result_code="5012"` (`docs/sre/slo-policy.md`, seção 2.4,
limitação 6). Um pod com o Oracle fora ou com o volume cheio aparece, portanto, como 5012
concentrado num `instance` (consultas 1 e 2) e queima o orçamento (Oracle fora costuma
derrubar também a readiness e aparecer como `OCSNotReady`; volume cheio não). O tipo de CCR
já orienta:

```promql
# 5012 por pod e tipo de CCR: só TERMINATION e EVENT num pod é típico de CDR que não grava
# (no store memory, UPDATE também, porque o ledger está no mesmo volume)
sum by (instance, request_type) (rate(ocs_diameter_requests_total{command="CCR", result_code="5012"}[5m]))

# o que o DRA entregou a cada OCS contra o que cada OCS contou
sum by (upstream) (rate(dra_requests_total{result="routed"}[5m]))
sum by (instance) (rate(ocs_diameter_requests_total{command="CCR"}[5m]))
```

O DRA conta como `routed` toda requisição de aplicação que recebeu resposta do OCS, 5012
inclusive; CER e DWR não passam por ali. Com a exceção de CCR contada, os dois totais devem
bater; diferença persistente num `upstream` aponta o pod em que o último recurso do peer
(`msg="request handler failed"`, sem `event`, 5012 não contado) está respondendo. A última
linha de `exc` (consulta de erros internos acima) diz a causa:
`No space left on device` e `Read-only file system` levam a `cdr-pipeline-stalled.md`; erros
`ORA-` e de conexão com o banco, a `oracle-performance.md`; `ConcurrencyError ... gave up`
é assinante quente (`ocs-high-latency.md`).

### `OCSNotReady`

O pod está de pé mas recusa tráfego (`/readyz` 503) ou não responde na porta de admin.
Enquanto não está Ready, sai do DNS do Service headless e o DRA deixa de mandar sessões
novas para ele; sessões já presas a ele por Destination-Host recebem 3002 do DRA.

```bash
kubectl -n ocs describe pod ocs-1 | sed -n '/Conditions/,/Events/p'
kubectl -n ocs port-forward pod/ocs-1 9300:9300 &
curl -s -i http://127.0.0.1:9300/readyz
curl -s http://127.0.0.1:9300/metrics | grep -E '^ocs_(ready|build_info|diameter_peers_connected)'
```

Causas mais comuns: Oracle inalcançável (egress da NetworkPolicy sem o CIDR do banco,
Secret de credenciais rotacionado, listener fora), pod preso em drenagem
(`event=shutdown.drain` sem fim), CrashLoopBackOff (`kubectl -n ocs logs ocs-1 --previous`).

## Mitigação (do menor para o maior risco)

| # | Ação | Quando | Custo e risco |
|---|---|---|---|
| 1 | Nada a reiniciar: confirmar que o pod problemático já está fora de rotação (NotReady) | Falha restrita a um pod que já falhou a readiness | Nenhum |
| 2 | Corrigir dependência (NetworkPolicy de egress, Secret, listener do Oracle) | `OCSNotReady` por store | Baixo; o pod volta sozinho quando `/readyz` passar |
| 3 | Pedir ao time de core para parar de mandar o RG novo, ou incluir o RG no plano | 5031 por RG desconhecido | Mudança tarifária reinicia todos os pods (imagem nova, ou anotação `checksum/tariffs` quando o plano vem do ConfigMap): cada pod perde suas sessões, um por vez. Usar `updateStrategy.rollingUpdate.partition` se der tempo |
| 4 | Escalar: `kubectl -n ocs scale statefulset ocs --replicas=4` | 3004 por sobrecarga | **Só com `OCS_STORE=oracle`.** No store `memory`, pod novo nasce com saldos semeados do zero. Alivia só sessões novas |
| 5 | Remover um pod defeituoso: `kubectl -n ocs delete pod ocs-1` | Um pod com erro e Ready | Perde as sessões em memória daquele pod (cerca de 1/N das sessões ativas); o encerramento faz DPR e drena `OCS_DRAIN_SECONDS` |
| 6 | Reverter a release: `helm -n ocs rollback ocs <REVISÃO>` | Versão nova com erro em todos os pods | Reinício de todos os pods, um por vez: **todas** as sessões ativas são perdidas ao longo do rollout. Se só o canário (partition) recebeu a versão, o custo é só o do canário |
| 7 | Troca de CCFH no core (`TERMINATE` ↔ `CONTINUE`) | Indisponibilidade longa e ampla | Decisão de negócio pela matriz pré-acordada (`transformation-playbook.md`, seção 8.2). Troca cliente caindo por receita perdida |

## Escalonamento

| Situação | Quem |
|---|---|
| Sem mitigação em 15 min, ou erro > 5 % | IC e líder de SRE |
| 5012 com `store="oracle"` | DBA de plantão (`oracle-performance.md`) |
| 5031, 3001, 3007, 3008, 3009 vindos de mudança no cliente | Time de core de pacotes (PCEF/PGW/SMF) |
| Componente de fornecedor envolvido | Matriz de `docs/sre/vendor-governance.md`, seção 7 |
| Mais de 30 min com CCFH `CONTINUE` | Revenue assurance, para estimar e registrar a perda |

## Verificação da recuperação

- [ ] `namespace_job:ocs_ccr_errors:ratio_rate5m` abaixo de 0,0005 por 15 min seguidos.
- [ ] `sum(rate(dra_requests_total{result!="routed"}[5m]))` igual a zero.
- [ ] `ocs_ready` igual a 1 em todos os pods e `dra_upstream_up` igual a 1 para todos os
      upstreams nos dois DRAs.
- [ ] Alerta resolvido (o rápido reseta pela janela curta de 5 min).
- [ ] Efeitos residuais: reservas presas (`reservation-leak.md`), CDRs das sessões perdidas
      (conciliação de `README.md`, campo `ledger_only_count`).
- [ ] Orçamento consumido registrado: `ocs-slo report --prometheus "$PROM" --json`. Se o
      incidente passou de 20 % do orçamento, postmortem obrigatório
      (`docs/sre/postmortem-template.md`).
