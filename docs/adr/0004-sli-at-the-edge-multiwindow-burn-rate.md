# 0004. SLI medido na borda e alertas multi-janela por burn rate

**Status:** aceito

## Contexto

O cliente de um OCS é o PCEF/SMF: o que importa é a resposta que ele recebe. Métricas só do OCS não
veem falhas geradas antes dele (3002 do DRA quando o nó da sessão sumiu, timeouts). Alertas por
limiar fixo de taxa de erro ou disparam demais em picos curtos ou demoram em degradações lentas.

## Decisão

- **SLI de disponibilidade**: respostas ruins são 3xxx, 5012 e 5031 e erros de transporte. 4010 e
  4012 são respostas corretas de negócio (assinante suspenso, sem crédito) e contam como boas.
  Objetivo 99,95 % em 30 dias.
- **SLI de latência**: CCR respondido em até 50 ms. Objetivo 99 %.
- **Duas fontes, mesmo orçamento**: as regras do OCS (`ocs_diameter_requests_total`) medem o que
  chegou ao OCS; as regras do DRA (`dra_requests_total{result=~"no_upstream|loop|timeout|error"}`) medem
  o que falhou antes. `DRAEdgeAvailabilityBurnFast` pagina pelo mesmo critério de 14,4x.
- **Burn rate multi-janela** (Google SRE Workbook, capítulo 5): página com 14,4x em 1 h e 5 min ou
  6x em 6 h e 30 min; ticket com 3x em 1 dia e 2 h ou 1x em 3 dias e 6 h. A janela curta faz o
  alerta parar logo depois da correção.
- **Política de error budget** ([slo-policy](../sre/slo-policy.md)): budget esgotado congela deploys
  que não sejam correção de confiabilidade.
- A demo mede o SLI no DRA, por requisição, com janelas comprimidas (30 dias → 10 min) e a mesma
  matemática (`src/ocs/sre/slo.py`), para que o efeito do caos apareça em segundos.

## Alternativas descartadas

- **Limiar fixo (ex.: erro > 1 % por 5 min)**: não tem relação com o orçamento e não distingue
  queima rápida de queima lenta.
- **Contar 4012 como erro**: transformaria uma campanha de recarga fraca em incidente de SRE.

## Consequências

- `ocs-slo gate` lê o mesmo Prometheus e pode bloquear um deploy com budget baixo.
- Exceção ao processar um CCR (store fora, disco de CDR cheio) é respondida 5012 pela aplicação
  Gy e entra no contador do OCS (evento `ccr.failed`; teste
  `test_processing_failure_is_answered_5012_and_counted_in_the_sli`). Só o último recurso do
  `peer.py` (`request handler failed`, exceções fora do processamento de CCR) continua fora. O
  DRA não cobre essa lacuna: toda requisição respondida, 5012 inclusive, conta como `routed`.
