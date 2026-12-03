# 0005. OCS como StatefulSet: identidade Diameter estável

**Status:** aceito

## Contexto

No Diameter cada nó tem uma identidade (Origin-Host) que os clientes gravam no Destination-Host
para os pedidos seguintes da sessão. Se um pod reinicia com outro nome, os CCR-U das sessões dele
chegam a um destino que não existe mais.

## Decisão

- OCS roda como **StatefulSet** (`ocs-0`, `ocs-1`, ...) com Service headless. O Origin-Host é
  `<nome do pod>.<realm>` e sobrevive a reinícios.
- O DRA descobre os nós pelo DNS do Service headless, que publica só pods Ready. Falha de DNS mantém
  o último conjunto conhecido.
- **Desligamento gracioso**: no SIGTERM o `/readyz` passa a 503, o nó envia DPR aos peers, drena os
  pedidos em voo por `OCS_DRAIN_SECONDS` e só então sai. `preStop` com `sleep` cobre a propagação
  do endpoint. `terminationGracePeriodSeconds` é maior que a drenagem.
- PodDisruptionBudget, anti-afinidade por zona e `topologySpreadConstraints` evitam perder dois nós
  ao mesmo tempo numa manutenção.
- DRA é um Deployment comum: não tem estado de sessão.

## Consequências

- Escalar o OCS muda o conjunto do HRW e move uma fração dos assinantes; sessões em curso continuam
  no nó de origem via Destination-Host.
- O chart está em [`deploy/helm/ocs/`](../../deploy/helm/ocs/); o game day de perda de pod está em
  [`docs/sre/postmortems/`](../sre/postmortems/).
