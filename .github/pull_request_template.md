## O que muda e por quê

<!-- Problema, decisão e alternativas descartadas. Link para issue/ADR quando houver. -->

## Como foi testado

<!-- Comandos executados e resultado: make test, make demo, helm template, terraform plan... -->

## Impacto operacional

- **SLO / error budget:** <!-- afeta disponibilidade (3xxx/5012/5031) ou latência (CCR <= 50 ms)? Orçamento atual (ocs-slo report) comporta o risco? -->
- **Tráfego Diameter / Nchf:** <!-- mudança de AVP, Result-Code, timers (Tx, Tw, Validity-Time), afinidade de sessão no DRA? -->
- **Cobrança e receita:** <!-- tarifa, ordem de consumo de buckets, CDR, ledger. Conciliação ocs-ra executada? -->
- **Dados pessoais (LGPD):** <!-- novo campo de log, métrica ou captura com MSISDN/IMSI? -->

## Rollout e rollback

- **Rollout:** <!-- canário, % de tráfego, janela, ordem (DRA antes/depois do OCS), migração de schema compatível com a versão anterior? -->
- **Rollback:** <!-- comando exato (helm rollback, revert de tag) e se o schema Oracle permite voltar -->
- **Sinal de abortar:** <!-- quais painéis/alertas indicam que o rollout deve parar -->

## Checklist SRE

- [ ] Impacto no SLO avaliado; o gate `ocs-slo gate` passa com o orçamento atual
- [ ] Rollback testado ou descrito passo a passo; migração de schema reversível ou expand/contract
- [ ] Alertas novos ou alterados em `deploy/helm/ocs/files/prometheus-rules.yaml`, com `runbook_url`
- [ ] Runbook em `docs/runbooks/` criado ou atualizado para o comportamento novo
- [ ] Dashboards em `deploy/helm/ocs/files/dashboards/` cobrem as métricas novas
- [ ] Contrato `docs/architecture/interfaces.md` atualizado (portas, env vars, métricas, CLIs, esquema)
- [ ] Nenhuma métrica nova com label de alta cardinalidade (assinante, sessão, IMSI)
- [ ] Logs novos seguem o esquema JSON e mascaram o assinante
- [ ] Sem segredo no diff (gitleaks), imagens e actions com versão fixada
