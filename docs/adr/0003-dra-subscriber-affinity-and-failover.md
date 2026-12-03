# 0003. DRA com afinidade por assinante e failover só em perda de conexão

**Status:** aceito

## Contexto

Clientes Diameter (PGW, SMSC, IMS AS) não devem manter malha completa com cada nó OCS. O estado de
uma sessão de crédito (reserva aberta, número de sequência) fica no nó que atendeu o CCR-I. Quando
um nó sai, o tráfego precisa ir para outro sem cobrar duas vezes.

## Decisão

- **Afinidade por assinante** com rendezvous hashing (HRW) sobre o Subscription-Id, com fallback
  para o Session-Id. Todas as réplicas do DRA calculam a mesma ordem sem coordenação, e remover um
  nó move apenas os assinantes que estavam nele. Afinidade por assinante mantém as operações de um
  mesmo saldo no mesmo nó, reduzindo conflitos de versão ([0002](0002-two-phase-reservation-optimistic-locking.md)).
- **Destination-Host fixa o nó.** CCR-U e CCR-T chegam com o Destination-Host do nó da sessão. Se
  esse nó está fora, a resposta é 3002 (UNABLE_TO_DELIVER) e o PCEF aplica o
  Credit-Control-Failure-Handling configurado.
- **Failover uma vez, só em perda de conexão**, reenviando com o bit T. Em **timeout não há
  failover**: o primeiro nó pode ter processado e cobrado; reenviar seria cobrança duplicada. A
  detecção de duplicata por (Session-Id, CC-Request-Number) no SBCF e no EBCF cobre o caso de
  retransmissão que chega ao mesmo nó.
- **Route-Record** em todo pedido encaminhado; pedido que já contém a identidade do DRA recebe 3005.
- Peers supervisionados com CER/CEA, Device-Watchdog (RFC 3539) e reconexão com backoff exponencial
  com jitter.

## Alternativas descartadas

- **Round-robin**: espalha as operações de um saldo por todos os nós e multiplica conflitos.
- **Hash por Session-Id**: estável por sessão, mas um SMS e uma sessão de dados do mesmo assinante
  caem em nós diferentes.
- **Retentar em timeout**: melhora o SLI aparente e cria cobrança em dobro.

## Consequências

- Perder um nó derruba as sessões abertas nele (3002 nos CCR-U seguintes); sessões novas vão para o
  sobrevivente. O teste `tests/test_e2e.py` cobre failover, 3002 e laço.
- Erros gerados no próprio DRA não aparecem nas métricas do OCS; ver [0004](0004-sli-at-the-edge-multiwindow-burn-rate.md).
