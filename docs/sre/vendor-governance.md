# Governança de fornecedores integrada ao SRE

Numa plataforma de charging, parte relevante da confiabilidade está em contrato: o
fornecedor do produto OCS (licença e suporte), a empresa de serviços gerenciados que opera a
primeira e a segunda linha, o suporte do Oracle, a nuvem ou o datacenter. Se esses contratos
medem outra coisa que não o nosso SLO, teremos meses em que o SLA de todo mundo está verde e
o cliente ficou sem dados. Este documento define o que pôr no contrato, como medir com os
nossos instrumentos e como conduzir a relação todo mês.

Princípio: **o fornecedor é parte do sistema, não uma caixa externa a ele.** Ele recebe
alertas, participa de postmortem, tem metas derivadas do SLO e é medido pelos mesmos dados.

## 1. Orçamento de confiabilidade dividido entre as partes

O SLO de disponibilidade é 99,95 % por CCR (`slo-policy.md`). Componentes em série
multiplicam disponibilidade, então o SLA de cada parte tem que ser mais apertado que o SLO
do serviço:

| Componente | Responsável | Meta contratual | Contribuição máxima de indisponibilidade (mês de 30 dias) |
|---|---|---|---|
| Produto OCS (software, suporte, correções) | Fornecedor do produto | 99,98 % | 8,6 min |
| Infraestrutura (cluster, rede, armazenamento) | Nuvem ou datacenter | 99,99 % | 4,3 min |
| Banco (Oracle, suporte e DBA gerenciado) | Fornecedor de banco ou serviço gerenciado | 99,99 % | 4,3 min |
| Nossa operação, mudanças e DRA | Time interno | Restante | 4,4 min |
| **Serviço** | | **99,95 %** | **21,6 min** |

Conta: 0,9998 × 0,9999 × 0,9999 = 0,99960; sobra cerca de 0,0001 (4,4 min) para nós. Se o
fornecedor do produto oferecer só 99,9 %, o SLO de 99,95 % já está perdido na assinatura do
contrato; ou se renegocia ou se rebaixa o SLO com o produto ciente.

## 2. Cláusulas que importam

| Cláusula | O que escrever | Por quê | Como medimos |
|---|---|---|---|
| Disponibilidade medida pelo nosso SLI | "Indisponível" é o intervalo em que a fração de CCRs ruins (`result_code` 3xxx, 5012, 5031 no OCS, mais 3002 gerados pelo DRA) fica ≥ 5 % do tráfego por minuto, do nosso alerta até a restauração. Degradação abaixo disso é incidente sem impacto de disponibilidade: conta para resposta e restauração, não para minutos indisponíveis. Fonte: nosso Prometheus, retenção de 13 meses | O relatório do fornecedor mede processo de pé, não CCR respondido. O SLO é por requisição; o contrato é por tempo. A definição faz a ponte e evita discussão a cada mês | Séries de `ocs_diameter_requests_total` e `dra_requests_total`, convertidas em incidentes com `service_impact` no CSV do `ocs-vendor-sla` |
| Exclusões | Só manutenção programada aprovada com 5 dias úteis de antecedência, dentro da janela acordada e sem estourar a duração declarada. O excedente conta. Força maior com definição fechada | Manutenção sem limite vira forma de esconder indisponibilidade | Campo `maintenance` no CSV, conferido contra o registro de mudanças |
| RPO e RTO | Saldo, reservas e ledger: RPO 0 (replicação síncrona). CDR fechado: RPO 0. RTO de 5 min para perda de nó (automático) e 30 min para perda de site. Sessões em curso perdidas na falha: o fornecedor declara por escrito e demonstra em game day | Saldo perdido é prejuízo ou reclamação; "failover com estado" anunciado em proposta costuma não sobreviver a um teste real | Game day em laboratório e em homologação (`deploy/chaos/`) com relatório assinado |
| Resposta e restauração por severidade | Tabela da seção 3, com relógio iniciando no **nosso** alerta ou chamado, o que vier primeiro | Relógio que começa quando o fornecedor "aceita" o chamado é relógio do fornecedor | Colunas `opened_at` (nosso alerta), `responded_at`, `restored_at` |
| Créditos de serviço | Faixas por disponibilidade apurada, mais crédito por violação de resposta e de restauração por severidade (seção 4), teto mensal de 30 % da mensalidade do serviço | Crédito é incentivo, não indenização. Teto baixo demais (5 %) não muda comportamento; alto demais o fornecedor precifica na proposta | `ocs-vendor-sla` |
| Falha crônica | Três meses seguidos, ou quatro em doze, abaixo da meta dão direito a rescisão por justa causa sem multa e com assistência de transição | Crédito não resolve um fornecedor que aceita pagar para não melhorar | Histórico de scorecards |
| Causa-raiz e plano de ação corretiva | RCA preliminar em 5 dias úteis, final em 15, com plano de ação datado. Ação vencida conta como descumprimento | Sem plano com data, o mesmo incidente volta | Postmortem conjunto (seção 6) |
| Janelas de mudança | Mudanças do fornecedor só na janela acordada (madrugada de terça a quinta, horário local), nunca nos dois últimos dias do mês nem nos dias de pico comercial acordados (réveillon, Natal, campanhas). Todo artefato entregue com SBOM e assinatura verificável | Virada de mês concentra recarga e renovação de pacote; pico de réveillon concentra SMS e dados | Pipeline (`.github/workflows/`), registro de mudanças |
| Compromisso de capacidade | TPS por nó ou licença com p99 ≤ 50 ms a 2x o pico contratado, demonstrado com o nosso gerador de carga antes do aceite. **Limite de licença nunca rejeita CCR**: excedente gera aviso e cobrança, não 3004 | Produto que limita por licença transforma pico comercial em indisponibilidade | `ocs-loadgen` em homologação; `result_code="3004"` no SLI |
| Acesso a logs, métricas e capturas | Métricas em formato Prometheus (ou mapeamento documentado para os nomes de `interfaces.md`), logs estruturados com assinante mascarado, direito de captura de pacotes Diameter e leitura das views de diagnóstico do banco, disponíveis em 15 min durante incidente | Sem dados, o diagnóstico fica refém do suporte do fornecedor | `scripts/diameter-capture.sh`, `ocs-pcap`, `ocs-oracle-doctor` |
| Vulnerabilidades | Correção de CVE crítica em 15 dias, alta em 30; aviso em 72 h de vulnerabilidade explorada | Charging guarda dado pessoal (LGPD) e é alvo de fraude | Trivy no pipeline sobre as imagens entregues |
| Saída e transição | Exportação de assinantes, saldos, reservas, CDRs e ledger em formato documentado, em até 30 dias, sem custo adicional; assistência de transição por 6 meses; identidades Diameter (realm, Origin-Host) e configuração de roteamento pertencem a nós | O custo de sair define o poder de negociação na renovação | O DRA na frente permite migrar por fatias de sessões novas, sem big bang |

## 3. Severidade, resposta e restauração

A mesma matriz de severidade do incidente interno (`transformation-playbook.md`, seção 8.2).
Valores de referência para o fornecedor do produto OCS:

| Severidade | Primeira resposta qualificada | Restauração (contorno) | RCA preliminar / final |
|---|---|---|---|
| SEV1 | 15 min, engenheiro com acesso, 24x7 | 2 h | 2 / 10 dias úteis |
| SEV2 | 30 min, 24x7 | 4 h | 5 / 15 dias úteis |
| SEV3 | 4 h úteis | 2 dias úteis | Sob demanda |
| SEV4 | 1 dia útil | Próxima versão | Não se aplica |

"Primeira resposta qualificada" é um engenheiro trabalhando no problema, não um e-mail
automático. Restauração é o serviço de volta ao SLI normal, mesmo que a correção definitiva
venha depois.

## 4. Como o `ocs-vendor-sla` apura disponibilidade e créditos

```bash
ocs-vendor-sla --contract examples/vendor-sla/contract.toml \
  --incidents examples/vendor-sla/incidents-2026-11.csv --period 2026-11 --out scorecard-2026-11.md
```

### 4.1 Entradas

**Contrato (TOML)**, um arquivo por contrato, versionado junto com o aditivo que o originou
(modelo em `examples/vendor-sla/contract.toml`):

| Chave | Conteúdo |
|---|---|
| `vendor`, `contract_id`, `service` | Identificação, repetida no scorecard |
| `monthly_fee`, `currency` | Mensalidade sobre a qual o crédito é calculado |
| `credit_cap_pct` | Teto do crédito no mês, em % da mensalidade |
| `[availability]` `target` | Meta de disponibilidade do mês |
| `[availability]` `tiers` | Lista de `{ below, credit_pct }`: abaixo de `below` %, crédito de `credit_pct` %; vale a faixa mais alta violada |
| `[severity.<SEV>]` | `response_minutes`, `restore_hours`, `response_credit_pct`, `restore_credit_pct`. Severidade sem bloco não gera violação nem crédito |

**Incidentes (CSV)**, uma linha por incidente do período, gerada a partir do registro de
incidentes e das janelas do SLI (modelo em `examples/vendor-sla/incidents-2026-11.csv`):

| Coluna | Conteúdo |
|---|---|
| `id` | Identificador do incidente |
| `severity` | Mesmo rótulo dos blocos `[severity.<SEV>]` do contrato (a ferramenta converte para maiúsculas) |
| `opened_at` | Nosso alerta ou chamado, o que vier primeiro (UTC, ISO 8601) |
| `responded_at` | Primeira resposta qualificada do fornecedor; vazio conta como violação |
| `restored_at` | Serviço restaurado (contorno aplicado); vazio é incidente aberto |
| `service_impact` | `true` se houve indisponibilidade pela definição da seção 2 |
| `attributable` | `vendor`, ou quem de fato causou (`customer` para nós); decidido no postmortem conjunto |
| `maintenance` | `true` se dentro de manutenção programada aprovada |
| `summary` | Uma linha de descrição |

### 4.2 Cálculo

1. Minutos do período: dias do mês × 1.440 (novembro de 2026: 43.200).
2. Minutos indisponíveis: de `opened_at` a `restored_at` (ou até o fim do período, se
   aberto) dos incidentes com `service_impact = true`, `attributable = vendor` e
   `maintenance = false`, recortados ao período. Intervalos sobrepostos são unidos: o mesmo
   minuto nunca conta duas vezes.
3. Disponibilidade = 1 - minutos indisponíveis / minutos do período.
4. Por incidente atribuível ao fornecedor e fora de manutenção: violação de resposta se
   `responded_at - opened_at` passa de `response_minutes`; violação de restauração se
   `restored_at - opened_at` passa de `restore_hours`. Cada violação soma o crédito da
   severidade. O relógio é corrido: "horas úteis" não é modelado.
5. Crédito total = faixa de disponibilidade + créditos por violação, limitado a
   `credit_cap_pct`; em dinheiro, × `monthly_fee`.

Aplicando as regras ao exemplo do repositório (contrato fictício de suporte, mais frouxo que
a seção 3 de propósito, para mostrar o que a apuração encontra num contrato típico: P1 com
restauração em 4 h, faixas de 5/10/20 % abaixo de 99,95/99,9/99,5 %, teto de 25 %, mensalidade
de BRL 180.000):

| Incidente | Sev | Impacto | Atribuível | Manutenção | Minutos indisponíveis | Resposta | Restauração | Crédito |
|---|---|---|---|---|---|---|---|---|
| INC-1101 | P2 | sim | vendor | não | 48 | 21 min | 0,8 h | 0 |
| INC-1102 | P3 | não | vendor | não | 0 | 80 min | 20 h | 0 |
| INC-1103 | P1 | sim | vendor | não | 56 | **23 min** (meta 15) | 0,93 h | 1 % |
| INC-1104 | P1 | sim | vendor | sim | 0 | 4 min | 1,17 h | 0 (manutenção) |
| INC-1105 | P2 | não | vendor | não | 0 | **47 min** (meta 30) | **9,4 h** (meta 8) | 1,5 % |
| INC-1106 | P2 | sim | customer | não | 0 | 11 min | 1,58 h | 0 (causa nossa: firewall) |
| INC-1107 | P3 | não | vendor | não | 0 | 35 min | aberto | 0 (61 h de 72 no fim do mês) |

Resultado: 104 min indisponíveis, disponibilidade 1 - 104/43.200 = **99,759 %**, abaixo de
99,9 %: faixa de 10 %. Violações: 2,5 %. Crédito total **12,5 %**, BRL 22.500,00, dentro do
teto. A pauta gerada pede RCA e plano de ação pela meta perdida, leva INC-1107 aberto para o
mês seguinte e manda registrar em ata a exclusão de INC-1106 (impacto real, atribuído a nós),
para que a atribuição não seja rediscutida depois.

Duas leituras que o número não dá sozinho. INC-1105 não tirou ninguém do ar, mas a
reconexão Diameter com o DRA secundário levou 9 h para voltar: no mês seguinte, com o DRA
primário fora, isso seria SEV1. E crédito não "quita" o compromisso de resposta: a violação
de INC-1103 vai para o scorecard e para a matriz de escalonamento mesmo paga.

O que o cálculo não faz por nós: decidir `attributable`. Isso sai do postmortem conjunto,
com evidência (captura, logs, métricas), e fica registrado no próprio postmortem. Disputa
sobre atribuição vai para o nível 2 da matriz de escalonamento antes da reunião mensal.

## 5. Ritual mensal de governança

Até o 5º dia útil do mês, 60 min, com o fornecedor.

| Bloco | Tempo | Conteúdo | Fonte |
|---|---|---|---|
| Scorecard | 15 min | Disponibilidade, créditos, cumprimento de resposta e restauração por severidade | `ocs-vendor-sla --out` |
| Nosso SLO | 10 min | Quanto do orçamento de erro do mês foi consumido por causa atribuível ao fornecedor | `ocs-slo report --json` |
| Incidentes e RCAs | 15 min | Estado das RCAs e dos planos de ação; ações vencidas | Postmortems conjuntos |
| Mudanças | 10 min | Mudanças do mês, taxa de falha, mudanças previstas e janelas de congelamento | Registro de mudanças, pipeline |
| Capacidade e riscos | 10 min | Crescimento de TPS e de sessões ativas, limites de licença, vulnerabilidades em aberto | Prometheus, Trivy |

Scorecard além do SLA (pontuação de 1 a 5 por item, tendência trimestral): qualidade das
RCAs (causa com evidência, não "erro humano"); planos de ação no prazo; taxa de sucesso das
mudanças do fornecedor; tempo para entregar dados pedidos durante incidente; proatividade
(problemas avisados pelo fornecedor antes de virarem incidente).

Saídas obrigatórias: créditos a cobrar (enviados ao financeiro na mesma semana; crédito
apurado e não cobrado é o desperdício mais comum de uma governança fraca), ações com dono
dos dois lados e atualização do registro de riscos.

## 6. Postmortem conjunto

Obrigatório para todo SEV1/SEV2 com componente do fornecedor envolvido, mesmo que a causa
depois se mostre nossa. Regras:

- Mesmo template (`postmortem-template.md`) e mesma regra de não culpar pessoas. Culpar a
  empresa também não ajuda: o objetivo é o plano de ação, não a atribuição.
- A atribuição (`attributable`) é decidida com evidência e registrada; é a única parte
  do postmortem que alimenta dinheiro.
- O fornecedor recebe as nossas métricas e capturas do período; nós recebemos os logs
  internos do produto. Assimetria de informação é sinal de cláusula de acesso mal escrita.
- Plano de ação do fornecedor com data entra no nosso backlog de acompanhamento e é revisado
  no ritual mensal.

## 7. Matriz de escalonamento

| Nível | Do nosso lado | Do lado do fornecedor | Gatilho |
|---|---|---|---|
| 1 Operacional | Plantão SRE / IC | Engenheiro de suporte de plantão | Qualquer chamado |
| 2 Gestão de serviço | Líder de SRE | Gerente de serviço (service delivery) | Resposta ou restauração estourada; SEV1 aberto há 1 h; disputa de atribuição |
| 3 Conta | Head de engenharia + gestor do contrato | Gerente de conta + diretor de suporte | SEV1 aberto há 4 h; RCA ou ação de plano vencida; dois meses seguidos abaixo da meta |
| 4 Executivo | Diretoria de tecnologia | Diretoria do fornecedor | Falha crônica (seção 2); risco de rescisão; incidente com repercussão regulatória ou de imprensa |

Escalar é procedimento, não ameaça: o fornecedor recebe a matriz junto com o contrato e sabe
exatamente o que leva a cada nível.

## 8. Anti-padrões

- **SLA verde, SLO vermelho.** Disponibilidade medida pelo fornecedor como "processo no
  ar". Remédio: cláusula de medição pelo nosso SLI.
- **Créditos não cobrados.** Apurados em planilha, esquecidos no fechamento. Remédio:
  `ocs-vendor-sla` mensal e envio ao financeiro como saída obrigatória do ritual.
- **Relógio do fornecedor.** Prazo contado a partir do aceite do chamado. Remédio: `start`
  é o nosso alerta.
- **Manutenção infinita.** Janela sem duração declarada. Remédio: excedente conta como
  indisponibilidade.
- **Dependência total para diagnóstico.** Só o fornecedor lê os logs do produto. Remédio:
  acesso como cláusula e treinamento do time em pcap Diameter (`ocs-pcap`, `network-triage.md`).
- **Contrato que impede o SRE.** Proibição de rodar game day ou teste de carga no ambiente
  do fornecedor. Remédio: direito a testes de resiliência em homologação, com aviso prévio.
