# Postmortem: <título curto que descreve o efeito, não a causa>

<!--
Como usar: copie para docs/sre/postmortems/AAAA-MM-DD-<slug>.md. Horários sempre em UTC.
Sem culpa: descreva o que o sistema permitiu e por que a ação parecia correta no momento.
Nomes de pessoas só nos papéis e nos donos de ação; nunca como causa.
Apague estes comentários antes de publicar.
-->

| Campo | Valor |
|---|---|
| Data do incidente | AAAA-MM-DD |
| Severidade | SEV1 / SEV2 / SEV3 (matriz em `transformation-playbook.md`, seção 8.2) |
| Estado | Rascunho / Em revisão / Publicado |
| Incident Commander | |
| Autor(es) | |
| Revisado em | |
| Tipo | Incidente real / Game day (laboratório) |

## 1. Resumo

Três a cinco frases: o que o cliente ou o negócio sentiu, por quanto tempo, a causa em uma
linha e o que impede a repetição.

## 2. Impacto

Números, com a consulta que os produziu.

| Dimensão | Valor | Como foi medido |
|---|---|---|
| Duração do impacto (início → restauração) | | Séries do Prometheus, não o ticket |
| CCRs ruins (SLI do OCS) | | `sum(increase(ocs_diameter_requests_total{command="CCR", result_code=~"3[0-9]{3}\|5012\|5031"}[<duração>]))` |
| CCRs que não chegaram ao OCS (visão do DRA) | | `sum(increase(dra_requests_total{result=~"no_upstream\|timeout\|error\|loop"}[<duração>]))` |
| 5012 por exceção | | Já incluídos nos CCRs ruins acima; linhas `event=ccr.failed` nos logs dos pods OCS no período, com a causa na última linha de `exc`. Fora do SLI só o último recurso do peer: linhas `msg="request handler failed"` (`docs/sre/slo-policy.md`, seção 2.4, limitação 6) |
| CCRs acima de 50 ms | | `ocs_diameter_request_duration_seconds_bucket` (`le="0.05"`) versus `_count` |
| Sessões afetadas | | Logs `event=ccr.processed` por `session_id`, ou pcap (`ocs-pcap`) |
| Comportamento esperado no PCEF | | CCFH configurado: `TERMINATE` (sessões derrubadas) / `CONTINUE` (uso sem tarifação) |
| Orçamento de erro consumido | | % do orçamento de 30 dias (disponibilidade e latência), `ocs-slo report` |
| Receita: vazamento estimado | R$ | Uso não tarifado estimado; `ocs_overusage_units_total`; preço do plano |
| Receita: divergência CDR × ledger | `mismatch_count`, `cdr_only_count`, `ledger_only_count` e diferença em R$ | `ocs-ra --cdr-dir ra/cdr --ledger-dir ra/ledger --json` (coleta e exportação em `docs/runbooks/README.md`, seção "Conciliação com `ocs-ra`"); sessão perdida aparece só em `ledger_only_count` |
| Saldo preso em reservas | R$ / reservas / minutos | `stale_reservations.sql`, `ocs_active_reservations` |
| CDRs perdidos ou atrasados | | `ocs_cdr_records_total` versus CCR-T e CCR-EVENT bem-sucedidos; linhas nos arquivos `cdr-<nó>-AAAAMMDDHH.jsonl` da janela |
| Contatos de clientes | | Atendimento |
| Atribuível a fornecedor? | `vendor` ou quem causou (`customer` quando fomos nós), com a evidência | Coluna `attributable` do CSV do `ocs-vendor-sla` (`vendor-governance.md`, seção 4.1); com causa mista, decide a causa do início do impacto e a outra parte vai para a ata |

## 3. Linha do tempo (UTC)

| Horário | Evento | Fonte |
|---|---|---|
| | Mudança ou gatilho | Pipeline, CAB, chaos |
| | Início do impacto | Métrica |
| | Primeiro alerta (nome) | Alertmanager |
| | Reconhecimento | Ferramenta de plantão |
| | Severidade declarada, IC designado | Canal de incidente |
| | Mitigação aplicada (qual) | |
| | Serviço restaurado | Métrica |
| | Encerramento (efeitos residuais resolvidos: reservas, CDRs, conciliação) | |

## 4. Detecção

- Tempo para detectar (início do impacto → primeiro alerta acionável):
- Quem ou o que detectou: alerta / centro de operações / cliente / fornecedor.
- O alerta certo disparou? Algum sinal teria avisado antes (DRA antes do OCS, latência antes
  de erro, receita antes de erro)?
- Houve alerta que deveria ter disparado e não disparou, ou que disparou sem ajudar?

## 5. Resposta e recuperação

- Runbook usado e se foi suficiente (passos ausentes, passos errados).
- Mitigações consideradas, a escolhida e por quê (risco de cada uma).
- Decisões de negócio tomadas (ex.: troca de CCFH), quem decidiu e quando.

## 6. Fatores contribuintes

Não existe causa-raiz única em sistema distribuído. Liste os fatores, cada um com evidência.

| Fator | Evidência | Categoria |
|---|---|---|
| | | Técnico / Processo / Observabilidade / Fornecedor / Capacidade |

Perguntas que costumam render: por que o sistema permitiu? Por que a ação parecia certa? Por
que não detectamos antes? Por que a mitigação demorou o que demorou?

## 7. O que funcionou

Tão importante quanto o que falhou: é o que não pode ser perdido na próxima mudança.

## 8. Onde tivemos sorte

Condições que reduziram o impacto por acaso (horário de baixo tráfego, pessoa certa
acordada) e que não podemos assumir da próxima vez.

## 9. Ações

| # | Ação | Tipo | Prioridade | Dono | Prazo | Rastreio |
|---|---|---|---|---|---|---|
| 1 | | Prevenir / Detectar / Mitigar / Processo | P0 / P1 / P2 | | AAAA-MM-DD | |

Prioridades: P0 previne recorrência de SEV1, prazo de 14 dias; P1, 30 dias; P2, 90 dias. Ação
sem dono e sem data não entra na tabela. "Ter mais cuidado" não é ação.

## 10. Lições e referências

- Runbooks, dashboards, PRs, capturas (`ocs-pcap`), relatórios (`ocs-oracle-doctor`,
  `ocs-ra`) usados.
- Postmortems relacionados.
- ADR aberto em consequência, se houver (`docs/adr/`).
