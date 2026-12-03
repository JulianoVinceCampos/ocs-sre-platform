# Política de SLO e error budget do OCS

Este documento define o que "o OCS está funcionando" significa em números, quanto de falha
cabe em 30 dias e o que acontece com o fluxo de mudanças quando esse orçamento acaba. Os
nomes de métricas, alertas e comandos são os de `docs/architecture/interfaces.md`; os
objetivos e janelas que as ferramentas leem estão em `config/slo.toml`.

Dono do SLO: líder de SRE da plataforma de charging. Co-signatário: product owner de
charging/BSS. Revisão formal: trimestral (seção 8).

## 1. Por que SLO em charging é diferente

Num OCS, falha não é só "usuário sem serviço". Cada CCR que não recebe resposta útil é
resolvido pelo PCEF/SMF segundo o Credit-Control-Failure-Handling (CCFH) configurado no
elemento de rede:

- `TERMINATE`: o PCEF derruba a sessão. Impacto direto no cliente (dados caem, chamada VoLTE
  não completa).
- `CONTINUE`: o tráfego segue sem tarifação. O cliente não percebe; a operadora perde receita
  (vazamento) e o pré-pago consome além do saldo.
- `RETRY_AND_TERMINATE`: tenta um servidor alternativo e, falhando, derruba.

Ou seja, a mesma falha técnica vira reclamação de cliente ou vazamento de receita dependendo
de uma configuração que não é nossa. Por isso o SLI mede a resposta do OCS, e a severidade do
incidente (ver `transformation-playbook.md`, seção 7) é decidida pelo efeito de negócio.

## 2. SLIs

### 2.1 Disponibilidade

Evento válido: todo CCR (`command="CCR"`, todos os `request_type`: `INITIAL`, `UPDATE`,
`TERMINATION`, `EVENT`) respondido pelo OCS.

Evento ruim: `result_code=~"3[0-9]{3}|5012|5031"`.

| Código | Nome | Classificação | Por quê |
|---|---|---|---|
| 2001 | DIAMETER_SUCCESS | bom | |
| 4010 | END_USER_SERVICE_DENIED | **bom** | Assinante suspenso (ex.: `5511990000003`). O OCS fez exatamente o que devia |
| 4012 | CREDIT_LIMIT_REACHED | **bom** | Sem saldo (ex.: `5511990000004`). Negar é a função do OCS; contar como ruim puniria o SLO toda virada de mês pré-pago |
| 5030 | USER_UNKNOWN | bom (vigiado à parte) | Problema de provisionamento, fora do OCS. Ver limitações, seção 2.4 |
| 3002 | DIAMETER_UNABLE_TO_DELIVER | ruim | Requisição não chegou a um OCS capaz de atendê-la |
| 3004 | DIAMETER_TOO_BUSY | ruim | Sobrecarga |
| 5012 | DIAMETER_UNABLE_TO_COMPLY | ruim | CCR fora de sequência ou inválido, falha injetada em game day e exceção interna no processamento do CCR (banco indisponível, disco cheio), registrada como `event=ccr.failed`. Ver limitação 6 da seção 2.4 |
| 5031 | DIAMETER_RATING_FAILED | ruim | Tarifa inexistente para o contexto (RG, zona, faixa horária): erro nosso de configuração |

A regra de ouro: **4010/4012 são bons porque a pergunta do SLI é "o OCS deu a resposta
correta a tempo?", não "o assinante conseguiu navegar?"**. A segunda pergunta é de negócio e
tem alerta próprio (`OCSCreditLimitSpike`, ver `docs/runbooks/revenue-anomaly.md`).

```promql
# fração de CCRs ruins (janela de 5 min)
sum(rate(ocs_diameter_requests_total{command="CCR", result_code=~"3[0-9]{3}|5012|5031"}[5m]))
/
sum(rate(ocs_diameter_requests_total{command="CCR"}[5m]))
```

O filtro `command="CCR"` é deliberado: CER, DWR e DPR também incrementam
`ocs_diameter_requests_total`. Com `DRA_WATCHDOG_INTERVAL=6` e conexões ociosas, os DWR são
poucos, mas são eventos "bons" baratos que diluiriam o denominador justamente quando o
tráfego real cai.

### 2.2 Latência

Evento bom: CCR respondido em até 50 ms, medido no OCS (bucket `le="0.05"` de
`ocs_diameter_request_duration_seconds`).

```promql
sum(rate(ocs_diameter_request_duration_seconds_bucket{command="CCR", le="0.05"}[5m]))
/
sum(rate(ocs_diameter_request_duration_seconds_count{command="CCR"}[5m]))
```

Por que 50 ms se o timer do PCEF (Tx) costuma ficar na casa dos segundos? Porque o limite
que importa está antes: `DRA_REQUEST_TIMEOUT=2.0` s. Um OCS com p99 de 50 ms tem 40x de folga
até o DRA desistir e responder 3002. Quando o p99 sobe para 300 ms, a cauda (p99,9) já
encosta em segundos e a latência vira indisponibilidade. O SLO de latência é o alarme
antecipado do SLO de disponibilidade. Além disso, CCR-I lento atrasa o estabelecimento da
sessão de dados e o setup de chamada VoLTE (RG 300), o que o cliente percebe.

### 2.3 Ponto de medição

O SLI oficial é medido no OCS porque é onde existe `result_code`. O DRA mede o que o OCS não
vê:

```promql
# requisições que nunca chegaram a um OCS (o DRA respondeu 3002)
sum(rate(dra_requests_total{result=~"no_upstream|timeout|error|loop"}[5m]))
/
sum(rate(dra_requests_total[5m]))
```

### 2.4 Limitações conhecidas (eventos que o SLI conta errado)

Escrevemos isto porque um SLI que mente em silêncio é pior que nenhum.

1. **3002 gerado pelo DRA não entra no SLI do OCS.** Quando um pod `ocs-N` morre, os CCR-U
   presos a ele por Destination-Host recebem 3002 do DRA; o OCS morto não conta nada. O game
   day de 15/10 (`postmortems/2026-10-15-gameday-ocs-pod-loss.md`) mostrou disponibilidade de
   100 % no SLI do OCS durante um evento com 79 respostas 3002. Mitigado em parte: o grupo
   `dra-sli.rules` de `prometheus-rules.yaml` calcula o SLI de borda
   (`namespace_job:dra_requests_failed:ratio_rate5m` e
   `namespace_job:dra_requests_failed:ratio_rate1h`, falha =
   `dra_requests_total{result=~"no_upstream|loop|timeout|error"}`) e o alerta
   `DRAEdgeAvailabilityBurnFast` (page, 14,4x sobre o mesmo orçamento de 0,05 %, janelas de 1 h
   e 5 min, `for: 2m`) pagina quando a borda queima. O SLI de borda ainda não está em
   `config/slo.toml`: `ocs-slo report` e `ocs-slo gate` avaliam só o SLI do OCS, então o
   orçamento gasto no DRA não aparece no relatório nem bloqueia deploy. Por isso o runbook
   `ocs-slo-burn.md` manda olhar sempre as duas visões.
2. **4012 causado por reserva órfã.** Se o saldo do assinante está preso numa reserva de um
   pod que caiu, o CCR-I seguinte pode receber 4012 legítimo do ponto de vista do ABMF, mas
   causado por falha nossa. Conta como bom até a reserva expirar (Validity-Time + carência).
   Vigiado por `OCSReservationExpirySpike` e `OCSCreditLimitSpike`.
3. **5030 em massa.** Um 5030 isolado é provisionamento; 5030 em 20 % dos CCR-I depois de um
   deploy ou de uma carga de base é falha nossa (store vazio, migração parcial). Vigiar
   `rate(ocs_quota_outcomes_total{outcome="user_unknown"}[15m])` no dashboard.
4. **5002 após perda de pod.** A sessão vive na memória do pod. Quando o DRA deixa de conhecer
   o `ocs-N` perdido (o IP sai do DNS do Service headless), um CCR-U com aquele
   Destination-Host é roteado pelo assinante para outro OCS, que não conhece a sessão; quando
   o `ocs-N` recriado volta, com a mesma identidade e nenhuma sessão, acontece o mesmo. Nos
   dois casos a resposta é DIAMETER_UNKNOWN_SESSION_ID (5002), que a regex não classifica como
   ruim.
5. **Nchf (5G) fora do SLO.** `ocs_nchf_requests_total` e `ocs_nchf_request_duration_seconds`
   existem, mas não compõem o SLI. Com SMF real em produção isso precisa mudar; no
   laboratório o tráfego Nchf é marginal.
6. **5012 por exceção: resolvido para o CCR; resta o último recurso do peer.** Antes, a
   exceção no processamento do CCR era respondida pela camada de peer Diameter e sumia do
   numerador e do denominador. Agora a aplicação Gy (`src/ocs/interfaces/gy.py`) captura a
   exceção (Oracle fora, conflito de concorrência que esgotou as tentativas,
   `No space left on device` ao gravar CDR ou ledger), registra `msg="ccr failed"` com
   `event=ccr.failed` em nível ERROR (`session_id`, `request_type`, traceback no campo `exc`)
   e responde 5012 (`Error-Message` `internal error`). Esse 5012 entra em
   `ocs_diameter_requests_total{command="CCR",result_code="5012"}` e no histograma de
   latência: conta como ruim e queima o orçamento (teste
   `tests/test_e2e.py::test_processing_failure_is_answered_5012_and_counted_in_the_sli`). O que
   continua fora da métrica é o manipulador de último recurso do peer
   (`src/ocs/diameter/peer.py`, `msg="request handler failed"`, ERROR, sem `event`, campos
   `peer` e `command`, traceback em `exc`): ele também responde 5012 sem contar, mas só
   dispara para falha fora do processamento do CCR (por exemplo, defeito no tratamento de
   outro comando). Qualquer ocorrência dele é defeito a investigar, não ruído.

## 3. SLOs

| SLO | Objetivo | Janela | Orçamento |
|---|---|---|---|
| Disponibilidade | 99,95 % dos CCRs bons | 30 dias corridos (rolante) | 0,05 % |
| Latência | 99 % dos CCRs em até 50 ms | 30 dias corridos (rolante) | 1 % |

Por que não 99,99 %: com estado de sessão em memória e Destination-Host fixo, cada perda de
pod custa respostas 3002 que nenhuma redundância remove (ver game day). 99,99 % em 30 dias
são 4,3 min de indisponibilidade total; uma única janela de manutenção de Oracle mal
executada o consumiria. Prometer o que a arquitetura não entrega só gera exceções à política,
e uma política com exceções frequentes deixa de ser política.

## 4. Matemática do orçamento

Janela: 30 dias = 43.200 min = 2.592.000 s.

### 4.1 Em minutos

| SLO | Orçamento | Equivalente em indisponibilidade total | Com 1/3 do tráfego afetado (1 de 3 pods) |
|---|---|---|---|
| 99,95 % disponibilidade | 0,05 % | 21,6 min | 64,8 min |
| 99 % latência | 1 % | 432 min (7,2 h) | 1.296 min (21,6 h) |

### 4.2 Em CCRs

O orçamento real é contado em requisições, não em minutos: 21,6 min às 4 h da manhã valem
menos CCRs que 21,6 min às 20 h.

| Tráfego médio | CCRs em 30 dias | CCRs ruins permitidos (0,05 %) | CCRs lentos permitidos (1 %) |
|---|---|---|---|
| 500 TPS (laboratório) | 1.296.000.000 | 648.000 | 12.960.000 |
| 2.000 TPS | 5.184.000.000 | 2.592.000 | 51.840.000 |
| 10.000 TPS | 25.920.000.000 | 12.960.000 | 259.200.000 |

Conta de bolso a 500 TPS: um pod de 3 fora do ar por 1 min, com todo o seu tráfego virando
3002, custa 500 / 3 × 60 = 10.000 CCRs, ou 1,5 % do orçamento mensal.

### 4.3 Calculando com `ocs-slo calc`

Exemplo: 12 dias decorridos, 518.400.000 CCRs, 300.000 ruins.

```bash
ocs-slo calc --objective 99.95 --good 518100000 --total 518400000 --window-days 30 --elapsed-days 12
```

Conferência manual: a taxa de erro média é 300.000 / 518.400.000 = 0,0579 %, ou seja, burn
rate médio de 1,16x. Já foram consumidos 300.000 / 648.000 = 46,3 % do orçamento da janela
com 40 % do tempo decorrido. Mantido o ritmo, o orçamento acaba no dia 25,9. Pela tabela da
seção 6, isto já é o degrau de 25 % e se aproxima do de 50 %.

## 5. Alertas de burn rate

Alertas multi-janela, multi-taxa (`deploy/helm/ocs/files/prometheus-rules.yaml`). Burn rate
1x consome o orçamento exatamente em 30 dias; 14,4x consome em 50 h. A janela curta (1/12 da
longa) existe para o alerta parar de disparar poucos minutos depois da recuperação, em vez de
ficar 1 h vermelho por um evento já resolvido.

| Alerta | Janelas (longa e curta) | Burn rate | Erro disp. | Lentos lat. | Orçamento gasto até disparar | Horas até esgotar | Severidade |
|---|---|---|---|---|---|---|---|
| `OCSAvailabilityBudgetBurnFast` / `OCSLatencyBudgetBurnFast` | 1 h e 5 min | 14,4x | > 0,72 % | > 14,4 % | 2 % em 1 h | 50 h | page |
| (mesmos alertas) | 6 h e 30 min | 6x | > 0,30 % | > 6 % | 5 % em 6 h | 120 h | page |
| `OCSAvailabilityBudgetBurnSlow` / `OCSLatencyBudgetBurnSlow` | 1 d e 2 h | 3x | > 0,15 % | > 3 % | 10 % em 1 dia | 240 h | ticket |
| (mesmos alertas) | 3 d e 6 h | 1x | > 0,05 % | > 1 % | 10 % em 3 dias | 720 h | ticket |

Em CCRs a 500 TPS (disponibilidade): 14,4x são 3,6 CCRs ruins por segundo (12.960 em 1 h);
6x são 1,5/s (32.400 em 6 h); 3x, 0,75/s (64.800 em 1 dia); 1x, 0,25/s (64.800 em 3 dias).

O que cada um significa para quem recebe:

- **14,4x (page):** "em dois dias não sobra nada". Algo quebrou agora: pod em crash, Oracle
  travado, tarifa nova sem preço para uma zona. Responder em minutos.
- **6x (page):** degradação que não é óbvia em gráfico de 1 h. Comum: um pod com Oracle lento
  ou um tipo de CCR (só `UPDATE`, só RG 300) falhando.
- **3x (ticket):** tratar no mesmo dia útil. Típico: 5031 para uma zona de roaming pouco usada.
- **1x (ticket):** "do jeito que está, terminamos o mês no zero". Entra na revisão semanal.

Expressão da taxa de queima, para conferir o alerta à mão:

```promql
(
  sum(rate(ocs_diameter_requests_total{command="CCR", result_code=~"3[0-9]{3}|5012|5031"}[1h]))
  /
  sum(rate(ocs_diameter_requests_total{command="CCR"}[1h]))
) / (1 - 0.9995)
```

Na regra, a taxa de erro já vem pronta das recording rules
`namespace_job:ocs_ccr_errors:ratio_rate5m` (e `_rate30m`, `_rate1h`, `_rate2h`, `_rate6h`,
`_rate1d`, `_rate3d`) e `namespace_job:ocs_ccr_latency_slow:ratio_rate5m` (mesmas janelas). O
orçamento restante na janela de 30 dias está em
`namespace_job:ocs_slo_availability:error_budget_remaining` e
`namespace_job:ocs_slo_latency:error_budget_remaining` (1 = intacto, 0 = esgotado, negativo =
SLO violado). Os alertas rápidos exigem a condição por 2 min (`for: 2m`); os lentos, por 15
min.

`OCSHighLatencyP99` (ticket) é a visão por pod: p99 acima de 100 ms por 15 min num único
`instance`, ignorando pods com menos de 1 CCR/s. Um pod degradado se esconde no SLI agregado
dos outros dois; este alerta o encontra. `OCSNotReady` (ticket) avisa pod fora de rotação por
5 min; sozinho não queima orçamento, mas reduz a margem para a próxima falha.

Tráfego baixo: de madrugada o laboratório cai para dezenas de TPS e 1 erro em 500 CCRs já é
0,2 %. Os alertas de page exigem a janela curta e a longa ao mesmo tempo, o que filtra a
maioria dos picos isolados; se mesmo assim gerarem ruído, o caminho é exigir volume mínimo na
regra, não afrouxar o objetivo.

## 6. Política de error budget

Consumo medido na janela rolante de 30 dias pelo `ocs-slo report`. Vale o pior dos dois SLOs.

| Orçamento consumido | Consequência | Quem decide |
|---|---|---|
| < 25 % | Fluxo normal. Deploys passam pelo gate padrão | Time |
| ≥ 25 % | Revisão semanal identifica os três maiores consumidores (por `result_code`, `request_type`, pod) e abre ticket para cada um com dono | Líder de SRE |
| ≥ 50 % | Mudanças de alto risco (schema Oracle, plano tarifário, roteamento do DRA, versão nova de componente de fornecedor) exigem aprovação de SRE e canário de 24 h em 1 pod. Ao menos 1 item de confiabilidade entra na próxima sprint | Líder de SRE + tech lead de charging |
| ≥ 75 % | **Congelamento de features no caminho de charging.** O gate do perfil `feature` bloqueia (`--min-budget 0.25`). Entram só correções, segurança e mudanças regulatórias ou tarifárias obrigatórias com prazo legal. No mínimo metade da capacidade do time vai para ações de postmortem | Líder de SRE + product owner; divergência sobe para o head de engenharia |
| ≥ 100 % | **Congelamento total.** O gate do perfil `fix` bloqueia (`--min-budget 0.0`). Só a própria remediação e patches de segurança, com exceção registrada. Postmortem obrigatório para todo contribuinte acima de 20 % do orçamento. Trabalho de confiabilidade até o orçamento da janela rolante voltar a ser positivo. Se a causa for atribuível a fornecedor, aciona as cláusulas de `vendor-governance.md` | Head de engenharia + diretor de produto |

Regras que evitam a política virar papel:

- **Incidente único acima de 20 % do orçamento** gera postmortem, mesmo que o mês feche dentro
  do SLO.
- **Exceção ao congelamento** é registrada no PR com: motivo, risco, plano de rollback e as
  duas aprovações da linha correspondente. Exceção não "reseta" o orçamento.
- **Orçamento sobrando não é crédito para correr risco à toa**, mas é o argumento legítimo
  para aprovar o upgrade adiado ou o game day em horário de pico.
- **Falha de dependência conta.** Oracle, rede, DNS do cluster: o assinante não distingue. O
  orçamento é do serviço, não do time. O que muda é para quem vão as ações.

## 7. Gate de deploy no CD

A esteira em `.github/workflows/` cobre a parte que não depende de produção: `ci.yml` roda
testes, lint, Trivy na imagem e na IaC, SBOM e validação do chart; `release.yml` publica a
imagem e o chart assinados (cosign, SBOM e proveniência). O repositório não tem job de deploy
para um cluster: cada ambiente tem o seu, e o primeiro passo desse job, antes de tocar
produção, é consultar o Prometheus do ambiente:

```bash
# perfil feature: bloqueia com menos de 25 % de orçamento ou queimando a 6x ou mais
ocs-slo gate --prometheus "$PROM" --slo config/slo.toml --min-budget 0.25 --max-burn 6

# perfil fix (correções e segurança): bloqueia só com orçamento esgotado ou queima de page
ocs-slo gate --prometheus "$PROM" --slo config/slo.toml --min-budget 0.0 --max-burn 14.4
```

Código de saída diferente de zero falha o job e o deploy não acontece. O perfil é escolhido
pelo tipo de mudança declarado no PR; quem marca uma feature como `fix` para passar no gate
está burlando a política, e isso é assunto da revisão mensal, não do pipeline.

Por que `--max-burn`, além de `--min-budget`: um deploy durante um incidente ativo mistura
duas variáveis e atrapalha o diagnóstico. Com orçamento farto e burn de 10x agora, o certo é
esperar.

O que o gate compara, exatamente (`src/ocs/sre/slo.py`), para cada SLO de
`config/slo.toml` (disponibilidade e latência):

- orçamento restante na janela de 30 dias contra `--min-budget`;
- a **maior** taxa de queima entre todas as janelas dos `[[burn_alert]]` (5m, 30m, 1h, 6h, 3d)
  contra `--max-burn`. A de 5 min costuma mandar: um pico de 5 minutos a 6x bloqueia o perfil
  feature. É intencional; esperar 5 minutos custa pouco;
- qualquer `[[burn_alert]]` de severidade `page` disparando, nos dois perfis.

`config/slo.toml` tem três pares de janelas (14,4x, 6x e 1x). O par de 3x (1 d e 2 h) existe
só nas regras do Prometheus; `ocs-slo report` não o mostra.

Sequência de promoção:

1. Gate (perfil do PR).
2. Atualização de 1 pod `ocs-N` (canário), com `updateStrategy.rollingUpdate.partition` do
   chart (ex.: `partition=2` atualiza só `ocs-2`). O DRA distribui por rendezvous sobre o
   assinante, então o canário recebe as sessões novas da sua fatia de assinantes; sessões
   existentes continuam onde estão.
3. Observação de 30 min (24 h quando a linha de 50 % da política se aplica): taxa de erro e
   p99 do canário comparados com os demais pods (`sum by (instance)`).
4. Gate de novo. Passou, segue o rollout pod a pod.

Lembrete operacional que vale para qualquer rollout ou rollback: **cada pod reiniciado perde
as sessões que estavam nele** (estado em memória). Rollout de 3 pods afeta, em sequência,
todas as sessões ativas. Por isso rollback não é botão grátis em charging, e por isso o gate
roda antes, não depois.

## 8. Cadência de revisão

| Ritual | Frequência | Participantes | Saída |
|---|---|---|---|
| Revisão de alertas e páginas | Semanal, 30 min | On-call que sai, on-call que entra, líder de SRE | Alertas ajustados ou removidos (`oncall.md`, seção 6) |
| Revisão de orçamento | Semanal, 15 min, mesma reunião | Idem | Consumidores do orçamento com dono |
| Revisão de SLO com produto | Mensal | SRE, product owner, tech lead, revenue assurance | `ocs-slo report --json` do mês, status da política, ações de postmortem atrasadas |
| Revisão de fornecedores | Mensal | SRE, gestor do contrato, fornecedor | Scorecard `ocs-vendor-sla` (`vendor-governance.md`) |
| Revisão dos objetivos | Trimestral | Donos do SLO | Manter, apertar ou afrouxar 99,95 % / 99 % com base em: orçamento usado nos 3 meses, contatos de clientes no call center correlacionados com incidentes, custo de engenharia para o próximo "9" |

Critério para apertar o SLO: três meses seguidos usando menos de 25 % do orçamento **e**
evidência de que clientes percebem as falhas que sobraram. Sem a segunda condição, apertar só
encarece a operação.
