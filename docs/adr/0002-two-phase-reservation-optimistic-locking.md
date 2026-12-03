# 0002. Reserva em duas fases sobre um agregado com controle otimista

**Status:** aceito

## Contexto

Tarifação online precisa autorizar antes do uso (o assinante não pode gastar o que não tem) e
cobrar só o que foi usado. Um mesmo assinante pode ter várias operações simultâneas: duas sessões
PDN, uma ligação e um SMS, atendidas por nós OCS diferentes. Débito duplo ou saldo negativo são
incidentes de receita e de imagem.

## Decisão

- **Duas fases** no ABMF: `reserve` move disponibilidade para `reserved`; `commit(usado)` libera a
  reserva e debita exatamente o usado; `release` libera sem débito; `expire` devolve reservas cujo
  Validity-Time passou sem relatório (PCEF que caiu sem enviar CCR-T).
- **Agregado `Account`** (assinante, buckets, reservas, versão) lido e gravado inteiro.
- **Controle otimista**: `save(account, expected_version)` falha se outro nó gravou antes; a operação
  é refeita a partir de uma leitura nova, com backoff aleatório curto para contas disputadas. No
  Oracle é um `UPDATE subscriber SET version = version + 1 WHERE subscriber_id = :id AND
  version = :v` na mesma transação dos buckets, reservas e ledger.
- **Ordem de consumo**: franquias do tipo certo que se aplicam ao rating group (prioridade e depois
  validade mais próxima), depois dinheiro.
- **Ledger** de toda movimentação (`DEBIT`, `REFUND`, `TOPUP`, `EXPIRY`) para conciliação.

## Alternativas descartadas

- **Lock pessimista** (`SELECT ... FOR UPDATE`): serializa o assinante mas segura linhas durante a
  latência de rede do nó; sob falha do nó o lock fica até o timeout da sessão do banco.
- **Débito direto sem reserva**: não impede que duas sessões gastem o mesmo saldo.

## Consequências

- Conflitos viram retentativas (contador `Abmf.conflicts`); depois de `max_retries` a operação
  falha com `ConcurrencyError`. A afinidade por assinante do DRA ([0003](0003-dra-subscriber-affinity-and-failover.md))
  mantém os conflitos raros. Exportar esse contador como métrica é uma melhoria pendente.
- Reservas abandonadas dependem da expiração; o job `OCS_HOUSEKEEPING` faz isso no Oracle e o
  runbook [reservation-leak](../runbooks/reservation-leak.md) cobre a falha do job.
- `ocs-ra` consegue provar que cobrado (CDR) e debitado (ledger) batem.
