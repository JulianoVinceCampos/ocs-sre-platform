# Playbook de transformação: de NOC tradicional para SRE numa plataforma de charging

Este playbook descreve como levar a operação de um OCS de um modelo NOC (orientado a ticket,
dependente de fornecedor, mudanças manuais aprovadas em CAB, alertas de limiar de CPU) para
um modelo SRE (orientado a SLO, automação, mudanças com gates e engenharia de
confiabilidade). Cada prática aponta para o artefato deste repositório que a implementa
(tabela final, seção 13). O repositório é um laboratório: os números de "linha de base
típica" abaixo são faixas de referência para calibrar expectativa, não medições de uma
operadora.

## 1. Ponto de partida

O modelo tradicional não é incompetente; ele foi desenhado para outro problema. Em charging
ele costuma ter este formato:

- **Monitoração por elemento, não por serviço.** O NMS alerta CPU > 80 %, disco > 90 %,
  processo caído. Ninguém sabe dizer qual fração de CCRs falhou ontem.
- **Detecção pelo cliente.** O primeiro sinal de uma falha de tarifação é o call center
  ("cliente diz que o crédito sumiu") ou o fechamento de receita do mês.
- **Fornecedor como caixa-preta.** Diagnóstico profundo só com ticket no fornecedor do OCS,
  que pede pcap, que exige janela, que exige CAB.
- **CAB semanal para tudo.** Ajuste de Validity-Time e upgrade de versão passam pelo mesmo
  rito. Lead time de mudança de 7 a 15 dias. Mudança pequena demora, então se acumulam
  mudanças grandes, e mudança grande falha mais.
- **Conhecimento em pessoas.** Quem sabe que "às 21 h o Oracle fica lento" é o analista
  sênior do turno da noite, e isso não está escrito em lugar nenhum.

A transformação troca a pergunta "o elemento está de pé?" por "o serviço está entregando o
que o negócio precisa, e quanto risco ainda podemos correr?".

## 2. Avaliação de maturidade

Nota por dimensão = o maior nível cujos critérios são **todos** atendidos com evidência (um
artefato, uma consulta, um registro). Opinião não conta. Repetir a cada 90 dias.

| Dimensão | 1 Reativo | 2 Gerenciado | 3 Orientado a SLO | 4 Engenharia de confiabilidade |
|---|---|---|---|---|
| Observabilidade | Alertas de recurso (CPU, disco) por elemento | Métricas de aplicação expostas; dashboards por componente | SLIs de disponibilidade e latência por CCR; alertas de burn rate; logs estruturados com `event` estável | SLI medido também na borda (DRA); traces/pcap sob demanda; métricas de negócio (receita, vazamento) com alerta |
| Resposta a incidentes | Ticket na fila; quem vê, age | Plantão definido; escalonamento por telefone | Papéis (IC, comms, ops); matriz de severidade por impacto de cliente e receita; runbook por alerta | MTTD < 5 min e MTTR < 30 min em SEV1/2 por dois trimestres; game days mensais |
| Gestão de mudanças | CAB para tudo; execução manual por roteiro | Roteiros versionados; janela fixa | Pipeline com testes, segurança e gate de error budget; CAB só para alto risco | Entrega progressiva (canário) padrão; change failure rate < 10 % |
| Toil | Não medido | Medido uma vez | Medido por trimestre, ≤ 50 %; backlog de automação priorizado por retorno | ≤ 30 %; automação nasce junto com o serviço |
| Resiliência | Redundância "ativo/standby" nunca testada | Failover testado em janela | Experimentos de caos em laboratório com hipótese e resultado registrados | Caos recorrente em ambiente com tráfego; achados viram ADR |
| Capacidade | Compra por percepção | Planilha com picos históricos | Teste de carga reproduzível antes de release | Modelo de capacidade por TPS e por sessão ativa, revisado com o plano comercial |
| DevSecOps | Imagens sem rastreabilidade | Varredura de vulnerabilidade manual | SBOM, varredura e assinatura em todo build; IaC escaneado | Política de admissão aceita só imagem assinada; exceções com prazo |
| Fornecedores | SLA medido pelo fornecedor | Relatório mensal do fornecedor revisado | SLA medido pelo nosso SLI; scorecard mensal; créditos apurados | Contrato renegociado com cláusulas alinhadas a SLO; postmortems conjuntos |
| Conhecimento | Na cabeça das pessoas | Wiki desatualizada | Runbook versionado por alerta; postmortem sem culpa para SEV1/2 | Ações de postmortem fechadas no prazo > 80 %; runbooks testados em game day |
| Garantia de receita | Conciliação no fechamento do mês | Conciliação semanal manual | Conciliação CDR × ledger automática e diária com alerta | Vazamento estimado em tempo real (overusage, CCFH CONTINUE) |

Leitura típica no início: níveis 1 e 2, com Fornecedores e Toil em 1. A meta para 180 dias é
nível 3 em todas as dimensões. Nível 4 em tudo ao mesmo tempo não é meta; escolha duas.

## 3. Linha de base: o que medir nos primeiros 30 dias

Sem linha de base, toda melhoria vira opinião e o patrocínio executivo acaba no primeiro
incidente ruim. Nos primeiros 30 dias **não** se compra ferramenta: mede-se com o que existe
(exportação do sistema de tickets, logs do pipeline, Prometheus quando houver, diário de
tempo).

| Métrica | Definição operacional | Fonte nos primeiros 30 dias | Faixa típica de partida | Meta em 180 dias |
|---|---|---|---|---|
| MTTD | Início do impacto (reconstruído pelas métricas) até o primeiro alerta ou ticket acionável | Tickets de incidente dos últimos 6 meses + séries do Prometheus | 20 a 60 min; pior quando detectado pelo call center | < 5 min (SEV1/2) |
| MTTR | Início do impacto até serviço restaurado (não até ticket fechado) | Idem | 2 a 4 h | < 30 min (SEV1), < 2 h (SEV2) |
| Change failure rate | Mudanças que causaram incidente, rollback ou hotfix em até 7 dias / total de mudanças | Registro do CAB cruzado com incidentes | 15 a 25 % | < 10 % |
| Lead time de mudança | Pedido aprovado até em produção | Registro do CAB | 7 a 15 dias | < 2 dias para mudanças padrão |
| % alertas acionáveis | Alertas que levaram a uma ação humana necessária / total de alertas | Amostra de 2 semanas do NMS, classificada pelo turno | 5 a 15 % | ≥ 90 % das páginas |
| Detecção pela monitoração | Incidentes detectados por alerta / total de incidentes | Tickets | 40 a 60 % | > 90 % |
| Horas de toil | Horas em trabalho manual, repetitivo, automatizável e sem valor duradouro / horas de trabalho (sem reuniões) | Diário de tempo de 2 semanas, granularidade de 30 min | 60 a 80 % | ≤ 50 % |
| Páginas fora do horário | Acionamentos entre 22 h e 7 h por semana | Ferramenta de plantão ou registro telefônico | Não medido | ≤ 1 por semana |
| Vazamento conhecido | Divergências CDR × ledger por mês, em R$ | Conciliação existente (se houver) | Desconhecido | Medido diariamente com `ocs-ra` |

Regras de medição: (1) MTTD e MTTR em mediana e p90, nunca média, porque um incidente de 18
h distorce tudo; (2) definição escrita antes de coletar, para ninguém "ajustar" depois; (3)
o resultado vai para o patrocinador como está, inclusive se for ruim.

## 4. Roteiro 30/60/90/180 dias

### Dias 0 a 30: enxergar

| Entrega | Critério de pronto |
|---|---|
| Relatório de linha de base (seção 3) e avaliação de maturidade (seção 2) | Assinado pelo patrocinador |
| Contrato de interfaces: métricas, logs, alertas, portas | `docs/architecture/interfaces.md` aprovado; mudou aqui, muda no código no mesmo PR |
| SLIs e rascunho de SLO com o product owner | `config/slo.toml` com 99,95 % / 99 % e a justificativa de 4010/4012 como bons |
| Inventário de alertas do NMS | Cada alerta classificado: manter, rebaixar para ticket, apagar, substituir por burn rate |
| Diário de toil | 2 semanas de dados de todo o time de operação |
| Leitura do contrato do fornecedor | Lista das cláusulas existentes contra `vendor-governance.md`, seção 2 |

### Dias 31 a 60: alertar pelo que importa

| Entrega | Critério de pronto |
|---|---|
| Alertas de burn rate em produção | Regras em `deploy/helm/ocs/files/prometheus-rules.yaml`; 2 semanas em paralelo com os alertas antigos, comparando quem detectou primeiro |
| Runbook para todo alerta de page | `docs/runbooks/`, um por alerta, com PromQL e comandos testados |
| Dashboards de serviço | `deploy/helm/ocs/files/dashboards/` |
| Primeiro game day | Perda de pod OCS sob carga em laboratório (`deploy/chaos/`), com postmortem publicado |
| Postmortem sem culpa como processo | Template (`postmortem-template.md`) e um caso real ou de game day revisado |
| Conciliação diária | `ocs-ra` agendado, divergência abre ticket |
| Primeiro scorecard de fornecedor | `ocs-vendor-sla` rodado sobre os últimos 3 meses de incidentes |

### Dias 61 a 90: mudar com segurança

| Entrega | Critério de pronto |
|---|---|
| Política de error budget assinada | `slo-policy.md`, seção 6, com assinatura de engenharia e produto |
| Gate no CD | `ocs-slo gate` 2 semanas em modo informativo, depois bloqueante |
| Mudanças padrão fora do CAB | Deploy de imagem assinada e mudança de réplicas pré-aprovados via pipeline |
| Escala de plantão SRE + desenvolvimento | `oncall.md` em vigor; NOC como primeira linha com runbooks marcados |
| Matriz de severidade por impacto de charging | Seção 8, publicada e usada nos incidentes |
| Três maiores fontes de toil automatizadas | Medido no diário seguinte |

### Dias 91 a 180: engenharia de confiabilidade

| Entrega | Critério de pronto |
|---|---|
| Canário como padrão | Todo rollout do OCS começa por 1 pod com comparação automática |
| Game days mensais | Partição de rede DRA ↔ OCS, failover de Oracle, perda de nó, além de perda de pod |
| Contrato de fornecedor alinhado a SLO | Aditivo ou renovação com disponibilidade medida pelo nosso SLI |
| Painel executivo (seção 11) | Apresentado mensalmente por 3 meses seguidos |
| Toil ≤ 50 % | Segundo diário trimestral |
| Modelo de capacidade | `ocs-loadgen` em pipeline de performance; TPS por pod e por sessão ativa documentados |
| Reavaliação de maturidade | Nível 3 em todas as dimensões, com evidência |

## 5. Toil: inventário e eliminação

### 5.1 Como medir

Toil é trabalho manual, repetitivo, automatizável, tático, sem valor duradouro e que cresce
com o tráfego. Responder a um incidente novo não é toil; responder ao mesmo incidente pela
quinta vez é.

- Diário de tempo de 2 semanas por trimestre, em blocos de 30 min, com quatro categorias:
  toil, engenharia, plantão (incidente), overhead (reuniões, treinamento).
- `toil % = horas de toil / (horas totais - overhead)`.
- Incidente repetido (mesma causa já conhecida) conta como toil.
- **Orçamento de toil: ≤ 50 %.** Acima disso por dois trimestres, o time para de receber
  serviços novos e o excedente vira backlog prioritário de automação.

### 5.2 Inventário típico de uma operação de charging

| Tarefa manual | Frequência típica | h/mês | O que substitui | Artefato |
|---|---|---|---|---|
| Coletar pcap a pedido do fornecedor ou do time de core | 6x/mês × 2,5 h | 15 | Captura padronizada e análise automática | `scripts/diameter-capture.sh`, `ocs-pcap` |
| Testar conectividade com peer novo ou após mudança de rede | 4x/mês × 3 h | 12 | Teste L3/L4/L7 com código de saída | `ocs-netprobe`, `scripts/net-triage.sh` |
| Triagem inicial de pods em todo incidente (describe, eventos, logs) | 10x/mês × 0,5 h | 5 | Coleta em um comando | `scripts/k8s-triage.sh` |
| Conciliar CDR × saldo em planilha para disputa ou fechamento | 1x/mês × 16 h | 16 | Conciliação diária automática | `ocs-ra` |
| Relatório de SLA do fornecedor e cálculo de créditos | 1x/mês × 12 h | 12 | Scorecard calculado | `ocs-vendor-sla` |
| Verificar tablespace, jobs e SQL lento no Oracle | Diário × 0,5 h | 11 | Relatório sob demanda e alerta | `ocs-oracle-doctor` |
| Liberar saldo preso de assinante após falha | 8x/mês × 1 h | 8 | Expiração de reservas pelo sweeper e por `abmf_pkg.expire_reservations` | código do OCS, schema Oracle |
| Tirar peer de rotação antes de manutenção | 4x/mês × 1 h | 4 | SIGTERM → `/readyz` 503 → DPR → drenagem | comportamento do `ocs-server` |
| Reconhecer alerta de CPU sem ação | Diário | 10 | Apagar; substituir por burn rate | `prometheus-rules.yaml` |
| Calcular "quanto do mês já perdemos" para a diretoria | 2x/mês × 2 h | 4 | Relatório de SLO | `ocs-slo report` |

### 5.3 Retorno de automação

```
payback (meses) = horas para construir / (horas de toil eliminadas por mês - horas de manutenção por mês)
```

| Automação | Construção | Elimina | Manutenção | Payback |
|---|---|---|---|---|
| Captura + análise de pcap | 16 h | 15 h/mês | 1 h/mês | 1,1 mês |
| Scorecard de fornecedor | 40 h | 12 h/mês | 2 h/mês | 4 meses |
| Conciliação diária | 60 h | 16 h/mês | 3 h/mês | 4,6 meses |

Duas correções ao cálculo puro de horas: (1) automação usada **durante incidente** vale mais
do que as horas indicam, porque reduz MTTR e erro humano sob pressão; (2) o scorecard de
fornecedor costuma se pagar pelos créditos que deixam de ser esquecidos, não pelas horas.
Priorize por payback, e desempate por "usado em incidente".

## 6. Modelo operacional

### 6.1 Topologia de times

| Time | Tipo | Responsabilidade na plataforma de charging |
|---|---|---|
| Charging (produto) | Alinhado ao fluxo | Código do OCS: rating, ABMF, SBCF, EBCF; correções de causa-raiz; participa do plantão |
| SRE de charging | Habilitador + plantão | SLOs, política de budget, alertas, runbooks, game days, revisão de mudanças de alto risco, governança técnica de fornecedores |
| Plataforma | Plataforma | Kubernetes, Terraform, pipeline com gates, stack de observabilidade; o "caminho pavimentado" (chart Helm, regras e dashboards como código) |
| Centro de operações (ex-NOC) | Primeira linha | Vigia painéis de serviço, conduz comunicação, executa passos de runbook marcados como primeira linha, aciona o plantão |
| DBA Oracle | Serviço compartilhado | Performance, jobs (`abmf_pkg`), capacidade; plantão de segunda linha |
| Core de pacotes (PCEF/PGW/SMF) | Time parceiro | Configuração de CCFH, Tx, peers Diameter do lado cliente |
| Revenue assurance | Negócio | Dono das divergências de `ocs-ra`; decide recuperação de receita |

O NOC não é extinto: é requalificado. Os analistas que conhecem o comportamento do tráfego
são os melhores candidatos a SRE de charging, com trilha de formação (Kubernetes, PromQL,
Python, Diameter em pcap) e metade do tempo protegido para engenharia.

### 6.2 Modelo de engajamento de SRE

SRE assume o plantão primário de um serviço depois de uma revisão de prontidão para produção
(PRR). Critérios mínimos:

- SLO em `config/slo.toml` e alertas de burn rate ativos.
- Todo alerta de page tem runbook em `docs/runbooks/` (o link está no alerta).
- Dashboards publicados; logs com os campos fixos do contrato.
- Encerramento gracioso testado: SIGTERM → `/readyz` 503 → DPR → drenagem.
- Game day de perda de pod executado com postmortem.
- Teste de carga a 2x o pico esperado com `ocs-loadgen`, latência dentro do SLO.
- Plano de rollback testado, inclusive para mudanças de schema Oracle.

Critério de devolução: média acima de 2 páginas por plantão por 4 semanas, ou orçamento
esgotado em duas janelas seguidas com ações de postmortem não priorizadas. O pager volta para
o time de produto até a correção; SRE segue apoiando. Devolução não é punição, é o mecanismo
que mantém o incentivo de confiabilidade em quem escreve o código.

### 6.3 Plantão

Regras em `oncall.md`. Resumo: primário e secundário semanais, mínimo de 6 pessoas por
escala, meta de no máximo 2 incidentes por turno de 12 h, revisão semanal de qualidade de
alerta.

## 7. Gestão de mudanças: do CAB aos gates automatizados

O CAB não é removido; ele é reduzido ao que precisa de julgamento humano. O resto vira gate
automático com evidência melhor do que uma reunião consegue produzir.

| Classe | Exemplos em charging | Aprovação | Controles automáticos |
|---|---|---|---|
| Padrão (pré-aprovada) | Deploy de imagem do OCS/DRA, réplicas, regras de alerta, dashboards | Revisão de PR | Testes, lint, Trivy, SBOM, cosign, varredura de IaC, `ocs-slo gate`, canário |
| Normal | Plano tarifário (`config/tariffs.toml`), Validity-Time, parâmetros do DRA, Terraform de rede (security groups, NLB) | PR com 2 aprovadores; tarifa exige 1 aprovador de negócio | Os mesmos + teste de regressão de receita (abaixo) |
| Alto risco (CAB enxuto, 30 min semanais) | Schema Oracle (`db/oracle/schema/`), patch de Oracle, identidade Diameter (realm, Origin-Host), troca de versão de componente de fornecedor | CAB com plano de rollback testado | Os mesmos + janela de baixo tráfego + game day prévio quando aplicável |
| Emergencial | Remediação de incidente | IC + líder de SRE; registro posterior | `ocs-slo gate` perfil `fix` |

**Teste de regressão de receita para mudança tarifária.** Rodar `ocs-loadgen` com o mesmo
perfil (`--sessions`, `--updates`, `--usage-bytes`, `--sms-ratio`) contra o plano atual e o
novo em ambiente de teste, e comparar `sum by (service, zone) (increase(ocs_charged_amount_micros_total[10m]))`.
A diferença tem que bater com a intenção comercial da mudança. Um preço em centavos
digitado como reais aparece aqui como 100x, não na fatura do mês seguinte.

**Entrega progressiva com estado em memória.** Canário é 1 pod `ocs-N`
(`updateStrategy.rollingUpdate.partition` do chart); o DRA distribui por rendezvous sobre o
assinante, então o canário recebe as sessões **novas** da sua fatia de assinantes. O custo de
reverter o canário é perder as sessões que ele acumulou, não as da frota. A drenagem
(`OCS_DRAIN_SECONDS=10`) não salva sessões longas: uma sessão de dados dura horas. O que
salva é tirar o estado de sessão do pod, e essa é uma decisão de arquitetura (ADR em
`docs/adr/`), não de processo.

**Como provar que o CAB enxuto é seguro:** change failure rate por classe, antes e depois. Se
a classe "padrão" falhar mais que 10 % por dois meses, o gate está fraco e precisa de mais
teste, não de mais reunião.

## 8. Gestão de incidentes

### 8.1 Papéis

| Papel | Faz | Não faz |
|---|---|---|
| Incident Commander (IC) | Declara severidade, coordena, decide, registra decisões | Digitar comandos |
| Ops lead | Diagnostica e mitiga seguindo o runbook | Comunicar stakeholders |
| Comms | Atualiza centro de operações, atendimento ao cliente, negócio, a cada 30 min (SEV1) ou 60 min (SEV2) | Especular causa |
| Escriba | Linha do tempo com horário UTC | |
| Ligação externa | Fornecedor, core de pacotes, DBA | |

Em SEV3/4 a mesma pessoa acumula papéis.

### 8.2 Matriz de severidade por impacto de charging

O impacto tem dois eixos que o NOC tradicional mistura: cliente (sessões negadas ou
derrubadas indevidamente) e receita (uso sem tarifação, CDR perdido). A severidade é o pior
dos dois.

| Severidade | Impacto no cliente | Impacto em receita | Exemplos | Resposta |
|---|---|---|---|---|
| SEV1 | Mais de 5 % dos CCRs falhando, ou qualquer falha total de um serviço (dados, VoLTE, SMS) | Vazamento estimado acima de 10 % da receita esperada da hora, ou perda irreversível de CDR | `DRANoUpstreamAvailable`; Oracle indisponível; tarifa zerada em RG 100 | Page imediato, IC em 5 min, comunicação à diretoria em 15 min |
| SEV2 | 0,72 % a 5 % dos CCRs falhando por mais de 15 min (queima ≥ 14,4x) | Vazamento de 1 % a 10 %; CDR parado sem perda | `OCSAvailabilityBudgetBurnFast`; `OCSCDRPipelineStalled`; `OCSRevenueDrop` | Page, IC em 15 min |
| SEV3 | Degradação dentro do orçamento; segmento pequeno (uma zona de roaming, um RG) | Vazamento abaixo de 1 % | `OCSOverusageLeakage`; `OCSCreditLimitSpike` sem causa óbvia | Ticket no mesmo dia útil |
| SEV4 | Nenhum | Nenhum | Quase-incidente, game day | Registro e revisão semanal |

"Receita esperada da hora" = `sum(increase(ocs_charged_amount_micros_total[1h] offset 1w)) / 1e6`
em R$, mesma hora da semana anterior.

**A decisão de CCFH é de negócio.** Numa indisponibilidade longa, o core de pacotes pode
trocar o CCFH de `TERMINATE` para `CONTINUE`: os clientes param de cair e a operadora passa a
dar tráfego de graça. Quem decide essa troca, com que limite de tempo e quem desfaz precisa
estar acordado **antes** do incidente, numa matriz assinada pelo dono de produto e pela
diretoria de operações. Em incidente, o IC executa a matriz; não a inventa.

## 9. Postmortems sem culpa

- **Gatilhos:** todo SEV1 e SEV2; incidente que consumiu mais de 20 % do orçamento; qualquer
  perda de CDR; qualquer página respondida sem runbook; todo game day.
- **Prazo:** rascunho em 5 dias úteis, revisão em até 10.
- **Sem culpa de verdade:** "o operador rodou o comando errado" é sintoma. A pergunta é por que
  o sistema permitiu e por que o comando errado parecia certo.
- **Ações:** dono nominal, prioridade, data. P0 previne recorrência de SEV1 e vence em 14 dias;
  P1 em 30; P2 em 90. Ação sem dono não é ação.
- **Indicador:** percentual de ações fechadas no prazo, apresentado no painel executivo.
- **Com fornecedor:** postmortem conjunto obrigatório quando a causa envolver componente do
  fornecedor (`vendor-governance.md`, seção 5).

Template: `postmortem-template.md`. Exemplo: `postmortems/2026-10-15-gameday-ocs-pod-loss.md`.

## 10. Fornecedores dentro do modelo SRE

Resumo de `vendor-governance.md`: o SLA do contrato é medido pelo nosso SLI, não pelo
relatório do fornecedor; o scorecard mensal sai do `ocs-vendor-sla`; tempos de resposta e
restauração por severidade usam a mesma matriz da seção 8; postmortem conjunto com plano de
ação corretiva é obrigação contratual; acesso a logs e métricas é cláusula, não favor.

## 11. Painel executivo

Uma página, mensal. Nada de CPU média nem número de tickets fechados.

| KPI | Definição | Fonte | Meta |
|---|---|---|---|
| Atingimento de SLO | Disponibilidade e latência na janela, orçamento restante | `ocs-slo report --json` | 99,95 % / 99 %; orçamento > 0 |
| Impacto em cliente | CCRs ruins e sessões afetadas no mês | Prometheus (SLI do OCS e do DRA) | Tendência de queda |
| Receita em risco | Vazamento estimado (overusage, CCFH CONTINUE, divergências) e quanto foi recuperado | `ocs-ra`, `ocs_overusage_units_total` | Medido; recuperado > 80 % |
| MTTD / MTTR | Mediana e p90, SEV1/2 | Registros de incidente | < 5 min / < 30 min (SEV1) |
| Detecção pela monitoração | % de incidentes detectados por alerta | Registros de incidente | > 90 % |
| Change failure rate e frequência de deploy | Por classe de mudança | Pipeline | < 10 %; frequência crescente |
| Toil | % do tempo do time | Diário trimestral | ≤ 50 % |
| Saúde do plantão | Páginas por turno, % acionáveis, páginas noturnas | Revisão semanal de alertas | ≤ 2 por turno; ≥ 90 %; ≤ 1/semana |
| Fornecedores | SLA atingido, créditos apurados versus recebidos | `ocs-vendor-sla` | Créditos devidos 100 % cobrados |
| Ações de postmortem | % fechadas no prazo | Backlog | > 80 % |

## 12. Modos de falha comuns da transformação

| Modo de falha | Sinal | Como evitar |
|---|---|---|
| Renomear o NOC para SRE e manter o trabalho | Toil continua acima de 70 %; ninguém escreve código | Orçamento de toil com consequência; metade do tempo protegido para engenharia |
| SLO copiado do material de venda do fornecedor (99,999 %) | Orçamento sempre negativo; política ignorada | SLO a partir do que a arquitetura entrega hoje e do que o cliente percebe; apertar depois |
| SLO sem consequência | Orçamento esgotado e deploy segue normal | Gate no pipeline; política assinada por produto |
| Migrar 1:1 os milhares de alertas do NMS | Páginas sem ação; plantão exausto | Começar do zero pelos SLIs; alerta antigo só volta com justificativa |
| Remover o CAB antes de ter gates | Change failure rate sobe; CAB volta mais forte | Gates primeiro (testes, segurança, budget, canário), CAB depois |
| Automatizar processo ruim | Script que reinicia o processo travado toda noite | Perguntar por que trava antes de automatizar o reinício |
| Comprar plataforma antes de definir SLI | Ferramenta cara com os mesmos alertas de CPU | Contrato de métricas primeiro; ferramenta segue o contrato |
| Plantão imposto ao desenvolvimento sem reduzir ruído | Rotatividade; páginas ignoradas | Higiene de alertas antes de ampliar a escala |
| Teatro de métricas | MTTR cai porque o ticket fecha antes da restauração | Definição escrita na seção 3; auditoria por amostragem |
| Fornecedor fora da transformação | Nosso SLO cai, o SLA dele está verde | Contrato medido pelo nosso SLI (`vendor-governance.md`) |
| Perder o conhecimento de domínio | Ninguém mais lê um pcap Diameter | Requalificar o NOC; runbooks com o "porquê" de charging, não só o comando |

## 13. Mapa prática → artefato

| Prática | Artefato no repositório |
|---|---|
| Contrato único de métricas, logs, alertas e portas | `docs/architecture/interfaces.md` |
| SLIs, SLOs, objetivos lidos pelas ferramentas | `config/slo.toml`, `docs/sre/slo-policy.md` |
| Cálculo de orçamento e relatório | `ocs-slo report`, `ocs-slo calc` |
| Gate de error budget no CD | `ocs-slo gate` como primeiro passo do job de deploy de cada ambiente (`slo-policy.md`, seção 7) |
| Canário de um pod | `updateStrategy.rollingUpdate.partition` em `deploy/helm/ocs/values.yaml` |
| Alertas de burn rate e de negócio | `deploy/helm/ocs/files/prometheus-rules.yaml` |
| Dashboards como código | `deploy/helm/ocs/files/dashboards/` |
| Consultas de log padronizadas | `docs/observability/log-queries.md` |
| Runbooks por alerta | `docs/runbooks/` |
| Game days | `deploy/chaos/`, `docs/sre/postmortems/` |
| Postmortem sem culpa | `docs/sre/postmortem-template.md` |
| Plantão e qualidade de alertas | `docs/sre/oncall.md` |
| Diagnóstico de rede L3/L4/L7 | `ocs-netprobe`, `scripts/net-triage.sh`, `docs/runbooks/network-triage.md` |
| Captura e análise Diameter | `scripts/diameter-capture.sh`, `ocs-pcap`, `ocs-loadgen --pcap` |
| Triagem de Kubernetes | `scripts/k8s-triage.sh` |
| Teste de carga e regressão de receita | `ocs-loadgen` |
| Diagnóstico Oracle | `ocs-oracle-doctor`, `db/oracle/troubleshooting/`, `docs/runbooks/oracle-performance.md` |
| Garantia de receita | `ocs-ra` |
| Governança de fornecedores e créditos | `ocs-vendor-sla`, `docs/sre/vendor-governance.md` |
| DevSecOps (testes, Trivy, SBOM, cosign, IaC) | `.github/workflows/` |
| Decisões de arquitetura | `docs/adr/` |
