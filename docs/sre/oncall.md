# Política de plantão

Plantão existe para proteger o SLO e a receita, não para vigiar painéis. Se o plantão está
olhando gráfico sem alerta, o alerta está errado. Esta política cobre o OCS, o DRA e a
cadeia de CDR; o Oracle tem escala própria de DBA como segunda linha.

## 1. Escalas

| Item | Regra |
|---|---|
| Formato | Primário + secundário, ambos 24x7, por semana |
| Troca | Segunda-feira, 10 h (horário de Brasília). Nunca sexta: quem entra precisa de um dia útil com o time por perto |
| Tamanho mínimo | 6 pessoas por escala. Com menos, cada um fica de plantão mais de uma semana a cada 6 e a qualidade cai |
| Composição | SRE de charging e desenvolvedores do time de charging na mesma escala. Quem escreve o código também recebe a página |
| Secundário | Assume se o primário não reconhecer em 5 min; apoia em SEV1/2; é o primário da semana seguinte (continuidade) |
| Centro de operações | Primeira linha 24x7: acompanha painéis, conduz comunicação, executa passos de runbook marcados para primeira linha, aciona o primário |
| Remuneração e jornada | Seguem a política de RH vigente e a legislação aplicável (regime de sobreaviso e horas acionadas). Este documento não define valores |

Entrada na escala: uma semana de sombra (acompanha o primário, sem pager) e uma semana de
sombra reversa (com pager, com o primário acompanhando). Antes da primeira sombra, a pessoa
precisa ter: acesso validado ao cluster (`kubectl -n ocs get pods`), ao Prometheus, ao
Grafana, ao Oracle em leitura, ao portal de chamados do fornecedor e ao canal de
incidentes; ter rodado `scripts/k8s-triage.sh ocs` e `ocs-netprobe` no laboratório; ter
participado de um game day.

## 2. Metas de higiene de páginas

| Indicador | Meta | Ação se estourar por 2 semanas |
|---|---|---|
| Páginas por turno de 12 h | ≤ 2 | Revisão de alertas vira prioridade da sprint |
| Páginas acionáveis | ≥ 90 % | Alertas não acionáveis são rebaixados ou apagados |
| Páginas noturnas (22 h a 7 h) | ≤ 1 por semana | Avaliar se o alerta pode virar ticket para o horário comercial |
| Tempo para reconhecer (page) | ≤ 5 min (p90) | Revisar ferramenta, escala e cansaço |
| Alerta sem runbook | 0 | Alerta não entra em produção sem `runbook_url` |
| Mesma causa paginando 3 vezes no mês | 0 | Vira ação P1 com dono; o plantão não "se acostuma" |

Depois de uma noite com acionamento acima de 2 h, o primário começa o dia seguinte mais tarde
ou repassa o pager ao secundário por meio período, conforme a política de RH. Plantão cansado
é risco operacional, não questão de esforço.

## 3. Severidade e o que pagina

Só pagina o que exige ação humana em minutos para proteger cliente ou receita. A matriz
completa está em `transformation-playbook.md`, seção 8.2.

| Pagina (24x7) | Ticket (horário comercial) |
|---|---|
| `OCSAvailabilityBudgetBurnFast` | `OCSAvailabilityBudgetBurnSlow` |
| `OCSLatencyBudgetBurnFast` | `OCSLatencyBudgetBurnSlow` |
| `OCSDiameterPeersMissing` | `OCSHighLatencyP99` |
| `DRANoUpstreamAvailable` | `OCSNotReady` |
| `OCSCDRPipelineStalled` | `DRAUpstreamDown` |
| `OCSRevenueDrop` | `OCSReservationExpirySpike` |
| | `OCSCreditLimitSpike` |
| | `OCSOverusageLeakage` |

Runbooks: `docs/runbooks/README.md`.

## 4. Escalonamento

| Tempo desde a página | Sem reconhecimento | Sem mitigação |
|---|---|---|
| 5 min | Secundário | |
| 15 min | Líder de SRE | Primário declara severidade; SEV1/2 abre IC |
| 30 min | Head de engenharia | IC aciona especialistas: DBA (Oracle), core de pacotes (PCEF/PGW/SMF, CCFH), rede (NLB, security groups), fornecedor pela matriz de `vendor-governance.md` |
| 60 min (SEV1) | | Diretoria de operações e dono de produto, inclusive para a decisão de CCFH |

Regra: escalar cedo não é fraqueza. Ninguém é criticado por acordar alguém num SEV2 que
virou SEV4; o contrário, sim.

## 5. Passagem de plantão

Checklist da segunda-feira, 15 min, com quem sai e quem entra:

- [ ] Incidentes da semana: severidade, status, postmortem pendente e dono.
- [ ] Orçamento de erro: `ocs-slo report --prometheus "$PROM" --json`. Algum degrau da
      política (25/50/75/100 %) foi cruzado? Congelamento em vigor?
- [ ] Alertas silenciados: quais, por quê, até quando. Silêncio sem data de fim é removido.
- [ ] Mudanças da semana que entra: deploys agendados, mudanças tarifárias (virada de faixa
      horária gera rajada de CCR-U), janelas do fornecedor, manutenção de Oracle.
- [ ] Estado conhecido degradado: pods fora de rotação (`ocs_ready`), upstreams instáveis
      (`dra_upstream_up`), reservas vencidas no Oracle (`stale_reservations.sql`).
- [ ] Divergências abertas de `ocs-ra` e quem do revenue assurance acompanha.
- [ ] Chamados abertos com o fornecedor e próximo prazo contratual.
- [ ] Acessos funcionando para quem entra (teste real, não "acho que sim").

Registro da passagem no canal da escala, com os links.

## 6. Revisão semanal de qualidade de alertas

30 min, toda segunda após a passagem. Entrada: lista de todas as páginas e tickets
automáticos da semana.

Para cada página:

1. **Era real?** Havia impacto ou risco iminente de impacto em cliente ou receita?
2. **Precisava de humano agora?** Ou podia esperar o horário comercial?
3. **O runbook bastou?** Quais passos faltaram, quais estavam errados?
4. **Detectou cedo?** Algum outro sinal teria avisado antes (DRA antes do OCS, latência
   antes de erro)?
5. **Decisão:** manter, ajustar limiar ou janela, rebaixar para ticket, apagar, corrigir o
   runbook. Toda decisão vira PR em `deploy/helm/ocs/files/prometheus-rules.yaml` ou em
   `docs/runbooks/` na mesma semana.

Critérios automáticos para apagar ou rebaixar: alerta que disparou 3 vezes ou mais em 30
dias sem nenhuma ação; alerta que sempre dispara junto com outro mais específico; alerta de
recurso (CPU, memória) que não se correlacionou com queima de orçamento em 90 dias.

Indicadores da revisão vão para o painel executivo: páginas por turno, % acionáveis,
páginas noturnas, tempo para reconhecer.

## 7. Durante e depois do plantão

- Toda página gera registro com horário UTC de disparo, reconhecimento, mitigação e
  restauração. É daí que saem MTTD e MTTR.
- Todo SEV1/SEV2 e toda página respondida sem runbook geram postmortem
  (`postmortem-template.md`).
- Trabalho de plantão sem incidente é engenharia de confiabilidade: corrigir o alerta
  ruidoso, completar o runbook, automatizar o passo que foi feito à mão. O plantão não pega
  tarefas de sprint de feature.
