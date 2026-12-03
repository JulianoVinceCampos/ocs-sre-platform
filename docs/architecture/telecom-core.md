# Núcleo de tarifação: funções do OCS e fluxos de chamada

Este documento liga a arquitetura de referência de tarifação online (3GPP TS 32.296, 32.299 e
32.290/32.291) ao código. Cada função lógica do OCS existe como um módulo separado e testável.

## 1. Funções do OCS no código

| Função 3GPP | O que faz | Onde está |
|---|---|---|
| **SBCF**, Session Based Charging Function | Sessões de dados e voz (CCR-I/U/T): reserva por rating group, uso acumulado, Validity-Time, limiar de cota, supervisão de sessões ociosas, um CDR por (sessão, rating group) | [`src/ocs/charging/sbcf.py`](../../src/ocs/charging/sbcf.py) |
| **EBCF**, Event Based Charging Function | Eventos (CCR-E): SMS, conteúdo. Débito imediato, estorno, consulta de saldo e de preço | [`src/ocs/charging/ebcf.py`](../../src/ocs/charging/ebcf.py) |
| **ABMF**, Account Balance Management Function | Saldo em duas fases (reservar, confirmar, liberar, expirar), franquias antes do dinheiro, controle otimista de concorrência, ledger | [`src/ocs/charging/abmf.py`](../../src/ocs/charging/abmf.py) |
| **RF**, Rating Function | Zona pelo PLMN visitado, faixa horária no fuso do plano, cadência (ex.: voz 30/6), tarifação incremental, próximo instante de mudança de preço | [`src/ocs/charging/rating.py`](../../src/ocs/charging/rating.py) |
| **CDR / mediação** | CDRs e ledger em JSON Lines com rotação por hora e arquivo por nó | [`src/ocs/charging/cdr.py`](../../src/ocs/charging/cdr.py) |
| **Interface Gy/Ro** | DCCA (RFC 4006, TS 32.299) sobre Diameter (RFC 6733) | [`src/ocs/interfaces/gy.py`](../../src/ocs/interfaces/gy.py), [`src/ocs/diameter/`](../../src/ocs/diameter/) |
| **Nchf** | Nchf_ConvergedCharging (5G CHF), subconjunto JSON | [`src/ocs/interfaces/nchf.py`](../../src/ocs/interfaces/nchf.py) |
| **DRA** | Roteamento Diameter com afinidade, failover e detecção de laço | [`src/ocs/dra/`](../../src/ocs/dra/) |

A composição fica em [`src/ocs/charging/system.py`](../../src/ocs/charging/system.py): Gy e Nchf
chamam o mesmo SBCF, então um SMF 5G e um PGW-C 4G são tarifados pelas mesmas regras e debitam o
mesmo saldo.

```mermaid
flowchart LR
  PGW[PGW-C / PCEF] -- Gy CCR --> DRA
  SMSC[SMSC / IMS AS] -- Ro CCR-E --> DRA
  SMF[SMF 5G] -- Nchf HTTP --> NCHF
  DRA -- afinidade por assinante --> A[ocs-a]
  DRA --> B[ocs-b]
  subgraph OCS
    A --- GY[Gy adapter]
    NCHF[Nchf adapter]
    GY --> SBCF
    GY --> EBCF
    NCHF --> SBCF
    SBCF --> RF[Rating]
    EBCF --> RF
    SBCF --> ABMF
    EBCF --> ABMF
    SBCF --> CDR[(CDR JSONL)]
    EBCF --> CDR
    ABMF --> LEDGER[(Ledger JSONL)]
  end
  ABMF --> STORE[(Store: memória ou Oracle)]
```

## 2. Sessão de dados (Gy, SBCF)

Reserva em duas fases: o CCR-I reserva cota, cada CCR-U confirma o que foi usado e reserva de novo,
o CCR-T confirma o último uso e libera o resto. Nada é debitado sem uso reportado.

```mermaid
sequenceDiagram
  autonumber
  participant P as PGW (PCEF)
  participant D as DRA
  participant O as OCS (SBCF)
  participant R as RF
  participant A as ABMF
  P->>D: CCR-I (MSCC: RSU, Rating-Group 100)
  D->>O: CCR-I + Route-Record (rendezvous no assinante)
  O->>R: preço (zona, faixa horária, cadência)
  R-->>O: preço e valid_until
  O->>A: reserve(10 MiB)
  A-->>O: reserva ok (franquia data-30d)
  O-->>D: CCA 2001, GSU 10 MiB, Validity-Time, Volume-Quota-Threshold, Tariff-Time-Change
  D-->>P: CCA 2001
  Note over P: usa a cota; ao cruzar o limiar reporta antes de acabar
  P->>D: CCR-U (USU 4 MB, RSU) com Destination-Host = ocs-a
  D->>O: CCR-U (roteado pelo Destination-Host)
  O->>A: commit(4 MB) e reserve(nova cota)
  O-->>P: CCA 2001, nova GSU
  P->>D: CCR-T (USU final)
  D->>O: CCR-T
  O->>A: commit(uso final), release(resto)
  O->>O: grava 1 CDR por (sessão, rating group)
  O-->>P: CCA 2001
```

Regras implementadas e testadas:

| Situação | Comportamento | Teste |
|---|---|---|
| Sem saldo nem franquia | MSCC com 4012 (CREDIT_LIMIT_REACHED) | `tests/test_sessions.py`, `tests/test_demo.py` |
| Saldo acabando | última cota com Final-Unit-Indication (TERMINATE) | `tests/test_sessions.py` |
| Assinante suspenso | 4010 (END_USER_SERVICE_DENIED) | `tests/test_demo.py` |
| Assinante desconhecido | 5030 (USER_UNKNOWN) | `tests/test_sessions.py` |
| Rating group sem tarifa | 5031 (RATING_FAILED) no MSCC daquele rating group | `tests/test_sessions.py` |
| CCR-U/T de sessão inexistente | 5002 (UNKNOWN_SESSION_ID) | `tests/test_sessions.py` |
| CCR retransmitido (bit T) | resposta em cache por (Session-Id, CC-Request-Number), sem cobrar de novo | `tests/test_sessions.py` |
| Mudança de preço durante a sessão | Validity-Time limitado ao instante da mudança, Tariff-Time-Change enviado | `tests/test_sessions.py` |
| PGW some sem CCR-T | a reserva expira após Validity-Time e volta ao saldo (ledger `EXPIRY`) | `tests/test_abmf.py` |
| AVP obrigatório ausente | 5005 com Failed-AVP | `tests/test_e2e.py` |
| Laço de roteamento (Route-Record do próprio DRA) | 3005, o pedido não chega ao OCS | `tests/test_e2e.py` |
| Destination-Host aponta para nó fora | 3002 | `tests/test_e2e.py` |

## 3. Evento (Ro, EBCF)

```mermaid
sequenceDiagram
  participant S as SMSC
  participant D as DRA
  participant O as OCS (EBCF)
  participant A as ABMF
  S->>D: CCR-E, Requested-Action DIRECT_DEBITING, RSU 1 SMS
  D->>O: CCR-E
  O->>A: débito imediato (franquia sms-100 ou dinheiro)
  O-->>S: CCA 2001, GSU 1, Cost-Information
  S->>D: CCR-E, Requested-Action PRICE_ENQUIRY
  O-->>S: CCA 2001, Cost-Information (nada é debitado)
  S->>D: CCR-E, Requested-Action CHECK_BALANCE
  O-->>S: CCA 2001, Check-Balance-Result ENOUGH_CREDIT ou NO_CREDIT
```

`REFUND_ACCOUNT` devolve o valor e gera CDR de estorno. Retransmissões de CCR-E são respondidas do
cache: um SMS reenviado após timeout nunca cobra duas vezes.

## 4. 5G: Nchf_ConvergedCharging

| Operação | HTTP | Resposta | Equivalente Gy |
|---|---|---|---|
| create | `POST /nchf-convergedcharging/v3/chargingdata` | 201 + `Location` | CCR-I |
| update | `POST .../chargingdata/{ref}/update` | 200 | CCR-U |
| release | `POST .../chargingdata/{ref}/release` | 204 | CCR-T |

Simplificação de laboratório: HTTP/1.1 sem TLS nem OAuth2. Em produção a SBI usa HTTP/2 com mTLS e
tokens do NRF ([ADR 0006](../adr/0006-nchf-http11-subset.md)).

## 5. DRA: roteamento, failover e laço

```mermaid
sequenceDiagram
  participant P as PGW
  participant D as DRA
  participant A as ocs-a
  participant B as ocs-b
  P->>D: CCR-I (sem Destination-Host)
  Note over D: ranking HRW do assinante: [ocs-a, ocs-b]
  D->>A: CCR-I
  A--xD: conexão cai com o pedido em voo
  D->>B: mesmo CCR-I com bit T (failover, uma vez)
  B-->>D: CCA 2001
  D-->>P: CCA 2001 (Origin-Host ocs-b)
  P->>D: CCR-U com Destination-Host = ocs-a (que está fora)
  D-->>P: CCA 3002 UNABLE_TO_DELIVER (o estado da sessão está em ocs-a)
```

- **Afinidade por assinante** (rendezvous hashing): todas as réplicas do DRA calculam a mesma ordem
  sem coordenação, e remover um nó só move os assinantes daquele nó.
- **Failover só em perda de conexão**, nunca em timeout: no timeout o primeiro nó pode já ter
  cobrado, e reenviar seria cobrança duplicada.
- **Destination-Host fixa o nó**: se o nó que tem a sessão está fora, a resposta é 3002 e o PCEF
  decide (Credit-Control-Failure-Handling).
- **Route-Record**: o DRA se anota em cada pedido; se já está na lista, responde 3005 (laço).
- **Supervisão de peers**: CER/CEA, Device-Watchdog, reconexão com backoff exponencial com jitter,
  pausa maior depois de DPR.

## 6. Onde o saldo mora

O agregado `Account` (assinante, buckets, reservas, versão) é lido e gravado inteiro com controle
otimista. Dois CCR simultâneos do mesmo assinante (duas sessões PDN, uma ligação e um SMS) nunca
gastam o mesmo saldo: o segundo recebe conflito de versão e refaz a operação a partir do estado
novo.

| Store | Uso | Onde |
|---|---|---|
| Memória | testes, demo e laboratório | [`src/ocs/store/memory.py`](../../src/ocs/store/memory.py) |
| Oracle | `MERGE` de buckets, diff de reservas, `UPDATE ... WHERE version = :expected` | [`src/ocs/store/oracle.py`](../../src/ocs/store/oracle.py), [`db/oracle/schema/`](../../db/oracle/schema/) |

Na demo os dois nós OCS rodam no mesmo processo e compartilham o mesmo store em memória, como
compartilhariam o mesmo banco Oracle em produção. Fora desse processo único o store em memória
**não é compartilhado**: com `OCS_STORE=memory`, cada pod do StatefulSet (e cada `ocs-server` do
`scripts/demo.sh`) tem a sua cópia dos saldos. Funciona porque o DRA fixa o assinante num nó, mas
no failover o assinante cai num nó com outro saldo. Para mais de um nó com saldo coerente, use
`OCS_STORE=oracle`.

## 7. Garantia de receita

`ocs-ra` concilia o que foi **cobrado** (CDRs) com o que foi **debitado** (ledger) por
(sessão, rating group). A diferença precisa ser exatamente o valor das sessões ainda abertas;
qualquer outra divergência é vazamento de receita ou cobrança indevida
([runbook](../runbooks/revenue-anomaly.md)).
