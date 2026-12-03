# 0006. Nchf como subconjunto JSON sobre HTTP/1.1

**Status:** aceito (simplificação de laboratório)

## Contexto

No 5G o SMF fala com o CHF pela SBI: Nchf_ConvergedCharging (3GPP TS 32.290 e 32.291), HTTP/2,
TLS mútuo e tokens OAuth2 emitidos pelo NRF. O objetivo aqui é mostrar que o domínio de tarifação é
o mesmo para 4G e 5G, não reimplementar a pilha SBI.

## Decisão

- Expor `create` (201 + `Location`), `update` (200) e `release` (204) em
  `/nchf-convergedcharging/v3/chargingdata`, com o subconjunto de campos necessário para dados
  (`multipleUnitUsage`, `requestedUnit`, `usedUnitContainer`, `grantedUnit`, `validityTime`,
  `finalUnitIndication`, `resultCode`).
- Usar HTTP/1.1 sem TLS, com o servidor da biblioteca padrão ([0001](0001-stdlib-only-runtime.md)).
- O adaptador chama o **mesmo SBCF** do Gy: mesma reserva, mesmo saldo, mesmos CDRs.

## O que falta para produção

- HTTP/2 (h2c ou h2 com TLS) e mTLS entre NFs.
- Validação de token OAuth2 do NRF e registro do CHF no NRF.
- `ProblemDetails` completos, notificações (`chargingNotify`) e o restante dos campos do TS 32.291.

## Consequências

- O fluxo 5G é testável com `curl` e aparece no simulador da console.
- O README e este ADR deixam claro que é um subconjunto; não é apresentado como CHF completo.
