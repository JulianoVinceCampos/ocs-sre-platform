# Store Oracle do OCS

Esquema do ABMF (Account Balance Management Function) usado pelo `ocs-server` com
`OCS_STORE=oracle`, o pacote de housekeeping `abmf_pkg` e as consultas de troubleshooting
usadas pelo `ocs-oracle-doctor`. É uma implementação de referência de laboratório: roda no
CI contra Oracle Database 23ai Free (`gvenzl/oracle-free:23-slim`) como usuário de
aplicação sem privilégios de DBA. Os números citados aqui são ordens de grandeza de
engenharia, não medições de uma operadora.

Contrato dos nomes (tabelas, colunas, arquivos, aliases): `docs/architecture/interfaces.md`,
seção 6. Runbook de incidente: [`docs/runbooks/oracle-performance.md`](../../docs/runbooks/oracle-performance.md).

```
db/oracle/
├── schema/                    aplicados em ordem lexicográfica
│   ├── 010_tables.sql         tabelas, constraints, ledger e cdr particionadas
│   ├── 020_indexes.sql        índices secundários (LOCAL nas particionadas)
│   ├── 030_abmf_pkg.sql       pacote abmf_pkg (expiração e purge de reservas)
│   ├── 040_scheduler.sql      job OCS_HOUSEKEEPING (se houver CREATE JOB)
│   ├── 050_statistics.sql     preferências do otimizador por tabela
│   └── 090_seed_demo.sql      assinantes de demonstração (seção 11 do contrato)
└── troubleshooting/
    ├── top_sql_elapsed.sql    ┐
    ├── wait_events_ash.sql    │
    ├── blocking_sessions.sql  │ contrato do ocs-oracle-doctor:
    ├── log_file_sync.sql      │ uma instrução, sem variáveis de substituição,
    ├── hot_segments.sql       │ aliases fixos
    ├── tablespace_usage.sql   │
    ├── stale_reservations.sql ┘
    ├── plan_for_sql_id.sql    ┐
    ├── awr_top_events.sql     │ uso direto pelo DBA no SQL*Plus/SQLcl
    ├── sql_plan_changes.sql   │ (pedem &variáveis)
    ├── sessions_by_module.sql │
    ├── index_usage.sql        │
    └── redo_generation.sql    ┘
```

**Convenção dos arquivos.** Toda instrução termina com uma linha contendo apenas `/`. SQL
comum vai sem `;` final; blocos PL/SQL mantêm o `END;`. Não há comandos do SQL*Plus (`SET`,
`PROMPT`, `SPOOL`, `@`, `WHENEVER`) nem linhas em branco dentro de instruções SQL, então o
mesmo arquivo roda no aplicador Python, no SQL*Plus e no SQLcl.

## Modelo de dados

```mermaid
erDiagram
    SUBSCRIBER ||--o{ BALANCE_BUCKET : "possui"
    SUBSCRIBER ||--o{ RESERVATION : "reserva"
    RESERVATION ||--o{ RESERVATION_ALLOC : "financiada por"
    BALANCE_BUCKET ||--o{ RESERVATION_ALLOC : "financia"
    SUBSCRIBER ||..o{ LEDGER : "movimentos (sem FK)"
    SUBSCRIBER ||..o{ CDR : "uso (sem FK)"

    SUBSCRIBER {
        VARCHAR2 subscriber_id PK "MSISDN E.164 sem +"
        VARCHAR2 imsi UK
        VARCHAR2 status "ACTIVE SUSPENDED TERMINATED"
        VARCHAR2 tariff_plan
        NUMBER version "controle otimista"
        TIMESTAMP created_at "UTC"
        TIMESTAMP updated_at "UTC"
    }
    BALANCE_BUCKET {
        VARCHAR2 subscriber_id PK,FK
        VARCHAR2 bucket_id PK
        VARCHAR2 kind "MONETARY DATA VOICE SMS"
        VARCHAR2 rating_groups "100,101 ou NULL = todos"
        NUMBER amount "micros ou unidades"
        NUMBER reserved "0 <= reserved <= amount"
        NUMBER priority "menor consome antes"
        TIMESTAMP expires_at "UTC, NULL = não expira"
    }
    RESERVATION {
        VARCHAR2 reservation_id PK
        VARCHAR2 subscriber_id FK
        VARCHAR2 session_id
        NUMBER rating_group
        VARCHAR2 unit
        NUMBER granted
        TIMESTAMP created_at
        TIMESTAMP expires_at
        VARCHAR2 status "ACTIVE COMMITTED RELEASED EXPIRED"
    }
    RESERVATION_ALLOC {
        VARCHAR2 reservation_id PK,FK
        VARCHAR2 bucket_id PK,FK
        VARCHAR2 subscriber_id FK
        NUMBER units "retidas no bucket"
        NUMBER service_units "cobertas pela retenção"
    }
    LEDGER {
        NUMBER ledger_id PK "IDENTITY"
        VARCHAR2 subscriber_id
        VARCHAR2 session_id
        VARCHAR2 reservation_id
        VARCHAR2 bucket_id
        NUMBER rating_group
        NUMBER delta
        NUMBER service_units
        VARCHAR2 reason "DEBIT REFUND TOPUP EXPIRY"
        TIMESTAMP created_at "partição mensal"
    }
    CDR {
        VARCHAR2 cdr_id PK "chave de idempotência"
        VARCHAR2 session_id
        VARCHAR2 subscriber_id
        VARCHAR2 node
        VARCHAR2 service
        NUMBER rating_group
        NUMBER units_used
        NUMBER charged_micros
        TIMESTAMP created_at "partição diária"
    }
```

Decisões que não aparecem no diagrama:

- **Datas em UTC** (`TIMESTAMP(6)`, padrão `SYS_EXTRACT_UTC(SYSTIMESTAMP)`). `DEFAULT ON NULL`
  aplica o padrão mesmo quando o driver envia `NULL` explícito. Sem fuso na coluna, sem
  ambiguidade no horário de verão e na virada do dia das partições.
- **Dinheiro em micros** (`NUMBER(20)`, R$ 1,00 = 1.000.000): aritmética inteira, sem
  arredondamento binário, e a mesma unidade da métrica `ocs_charged_amount_micros_total`.
- **`ledger` e `cdr` sem foreign keys**, de propósito: são o registro financeiro e de
  auditoria, precisam sobreviver ao purge das reservas (7 dias) e estão no caminho de insert
  mais quente; uma FK custaria uma leitura de índice do pai a cada linha.
- **`rating_groups` como lista** (`"100,101"`): desnormalização consciente. O caminho de
  tarifação lê todos os buckets de um assinante num único range scan da PK e casa o
  Rating-Group em memória; uma tabela filha só acrescentaria um join. O `CHECK` valida o
  formato.
- **`INITRANS 4`** nas tabelas e índices OLTP: reserva slots de ITL no bloco para que
  transações concorrentes em linhas diferentes do mesmo bloco não esperem
  `enq: TX - allocate ITL entry`.

## Concorrência: controle otimista no agregado e CHECK

O assinante é o agregado (no sentido de DDD): saldo, reservas e buckets mudam juntos e
`subscriber.version` é a versão do conjunto. A aplicação lê o agregado sem lock, decide
(tarifação, escolha de buckets, cota a conceder) e grava numa transação curta que começa por:

```sql
UPDATE subscriber
   SET version = version + 1, updated_at = SYS_EXTRACT_UTC(SYSTIMESTAMP)
 WHERE subscriber_id = :id
   AND version = :v_lida
```

Zero linhas = alguém mudou o agregado no meio (outro CCR da mesma conta, o sweeper de
reservas); a aplicação descarta o que calculou e refaz. Por que assim:

- **Lock curto.** O lock da linha só existe entre esse `UPDATE` e o `COMMIT`: nenhuma ida
  e volta de rede, regra de tarifação ou espera de I/O fica com a linha travada. Com
  `SELECT ... FOR UPDATE` no início, o lock duraria a operação inteira.
- **Uma versão para o agregado, não por bucket.** Um débito pode tocar vários buckets
  (pacote social, depois pacote de dados, depois carteira); versionar cada bucket abriria
  espaço para decisões tomadas sobre um conjunto inconsistente.
- **`CHECK` como última linha de defesa.**
  `ck_bucket_balance CHECK (amount >= 0 AND reserved >= 0 AND reserved <= amount)` faz o
  banco recusar (ORA-02290) qualquer saldo impossível, mesmo vindo de um caminho de código
  com bug, de um script manual ou de uma migração. Saldo negativo em pré-pago é perda de
  receita e não pode depender só da aplicação estar certa.

O custo do otimista aparece sob contenção: muitas transações na mesma conta geram
conflitos e retrabalho (tempestade de retries). A aplicação limita as tentativas e usa
backoff com jitter; contas sabidamente quentes pedem outra modelagem (seção seguinte).

## Ordem de locks e prevenção de deadlock

Deadlock (ORA-00060) exige duas transações travando os mesmos recursos em ordem diferente.
Todos os caminhos que alteram saldo seguem a mesma ordem:

1. linha de `subscriber` (o `UPDATE` de versão acima, ou `SELECT ... FOR UPDATE`);
2. linhas de `balance_bucket` em ordem crescente de `bucket_id`;
3. `reservation`, `reservation_alloc` e insert no `ledger`.

Como todo mundo pega o assinante primeiro, ele funciona como mutex do agregado e os passos
seguintes nunca disputam entre si. A ordem por `bucket_id` é defesa em profundidade para
qualquer código que, por erro, pule o passo 1.

O `abmf_pkg.expire_reservations` vai além: trava o assinante e as reservas com
`FOR UPDATE SKIP LOCKED`. Ele **nunca espera** por uma linha que a aplicação segura (pula o
assinante e pega na próxima execução) e nunca segura um bucket enquanto espera um
assinante. Não há ciclo possível com a aplicação, e duas execuções concorrentes (job do
banco e sweeper da aplicação) dividem o trabalho em vez de enfileirar. Depois de travar o
assinante, ele relê as reservas vencidas, porque a varredura inicial é uma leitura
consistente sem lock e pode estar desatualizada.

Diagnóstico: um ORA-00060 gera trace com o grafo de deadlock no `alert.log`; "Rows waited
on" e as instruções das duas sessões mostram qual caminho fugiu da ordem.

## O problema da conta quente

Carteira compartilhada (plano família, conta corporativa, M2M/IoT com milhares de SIMs num
mesmo saldo) concentra todos os débitos numa linha. Cada CCR de qualquer membro trava a
mesma linha de `subscriber` e o mesmo bucket; a vazão daquela conta fica limitada a
1 / (duração da transação), e o resto espera em `enq: TX - row lock contention`. Com
transação de 2 ms (dominada pelo `log file sync`), o teto é da ordem de 500 débitos/s para
a conta inteira, e a fila aparece como latência de CCR para todos os membros.

Mitigações, da mais simples para a mais estrutural:

| Mitigação | Como | Custo |
|---|---|---|
| Transação curta | Lock o mais tarde possível, nenhuma chamada de rede dentro da transação, uma ida ao banco (array DML ou um bloco PL/SQL) | Disciplina de código |
| Cota maior para contas quentes | Granted-Service-Unit maior e Validity-Time maior reduzem o número de débitos por sessão | Mais saldo retido e maior exposição se o nó cair (devolvido pela expiração) |
| Sub-saldos | Dividir a carteira em N buckets (`main-0` ... `main-7`), cada sessão escolhe um por hash do Session-Id; rebalanceamento periódico ou "pegar emprestado" de outro sub-bucket quando o seu acaba | Saldo total = soma; regra de esgotamento mais complexa |
| Agregado menor | A versão (e o lock) ficam na carteira compartilhada, não em cada membro; membros sem saldo próprio não serializam entre si fora da carteira | Modelagem de dados diferente para contas compartilhadas |
| Contadores divididos | Contadores de uso (franquia consumida, limites de gasto) em N linhas somadas na leitura, em vez de uma linha atualizada por todos | Leitura soma N linhas |
| Lote com `SKIP LOCKED` | Processos em lote (expiração, recarga em massa, ajuste) pulam a linha ocupada em vez de enfileirar atrás do tráfego online | O lote precisa tolerar reprocessar depois |

O que **não** resolve: aumentar o pool de conexões (mais sessões esperando a mesma linha),
`COMMIT WRITE NOWAIT` (troca durabilidade de débito por latência, inaceitável para
cobrança) e matar a sessão bloqueadora sem entender quem ela é.

## Latência de commit (`log file sync`)

No OCS cada débito é um `COMMIT`: o saldo debitado precisa estar durável antes do CCA sair,
senão uma queda da instância devolve crédito já consumido ou, pior, aceita a mesma cota
duas vezes. Por isso a espera `log file sync` (a sessão aguardando o LGWR gravar o redo)
entra inteira em toda resposta Diameter, e o piso de latência do CCR é a latência de
escrita do redo.

- **Redo em armazenamento de baixa latência**: NVMe/SSD local ou array com cache de escrita
  protegido, separado dos datafiles, sem RAID 5/6 no caminho do redo. Meta: `log file
  parallel write` abaixo de 1 ms; com SLO de 50 ms no p99 do CCR, 2 ms de `log file sync`
  já consome uma fatia visível do orçamento.
- **Redo logs dimensionados**: troca a cada 15-20 min no pico. Logs pequenos geram
  `log file switch (checkpoint incomplete)`, que para todos os commits.
- **Lote não comita linha a linha.** Um purge ou ajuste em massa que comita a cada linha
  multiplica as escritas do LGWR e disputa a mesma fila de commit do tráfego online. O
  `abmf_pkg` comita por lote. Dentro de PL/SQL há ainda a otimização de commit: commits
  intermediários de uma chamada PL/SQL não esperam o LGWR, só o último antes de a chamada
  voltar ao cliente.
- **Data Guard síncrono** (`SYNC AFFIRM`) soma o RTT até o standby a cada commit. É uma
  decisão de RPO zero contra latência e precisa estar no orçamento de latência do SLO.
- **CPU do servidor**: com CPU saturada o LGWR demora a ser escalonado e `log file sync`
  fica muito maior que `log file parallel write`, mesmo com disco rápido.

Diagnóstico: `log_file_sync.sql` (compara `log file sync` e `log file parallel write`) e
`redo_generation.sql` (trocas de log por hora e sessões que mais geram redo).

## Particionamento e retenção

| Tabela | Partição | Por quê |
|---|---|---|
| `cdr` | `INTERVAL` diário em `created_at` | Retenção por `DROP PARTITION`: operação de dicionário, quase sem redo/undo. Um `DELETE` de um dia de CDRs geraria redo e undo para cada linha, disputaria o LGWR com os débitos e deixaria o segmento fragmentado |
| `ledger` | `INTERVAL` mensal em `created_at` | Extrato e conciliação consultam por período; a retenção é longa (fiscal), e partições antigas podem ir para tablespace somente leitura |

Índices `LOCAL` (alinhados à partição) somem junto com a partição. As chaves primárias
(`cdr_id`, `ledger_id`) não contêm a coluna de partição e por isso são índices globais;
`cdr_id` precisa ser único sozinho porque é a chave de idempotência do CDR. O purge mantém
o índice global com `UPDATE INDEXES`, que desde o 12c é manutenção assíncrona (só
metadados no momento do `DROP`; a limpeza das entradas órfãs fica para o job
`SYS.PMO_DEFERRED_GIDX_MAINT_JOB` ou `DBMS_PART.CLEANUP_GIDX`):

```sql
-- partições com nome gerado pelo sistema (SYS_Pnnn): referencie pela data
ALTER TABLE cdr DROP PARTITION FOR (TIMESTAMP '2026-09-01 00:00:00') UPDATE INDEXES
/
```

Cuidados:

- A partição do intervalo é criada no primeiro insert daquele dia (UTC). Se o tablespace
  estiver cheio, o primeiro CDR do dia falha: tudo normal até 00:00 UTC e nada depois
  (`docs/runbooks/cdr-pipeline-stalled.md`).
- Particionamento é opção paga do Enterprise Edition (incluída no Oracle Database Free).
  `010_tables.sql` tenta o DDL particionado e, só diante de ORA-00439 (feature not
  enabled), cria as tabelas sem partição; `020_indexes.sql` faz o mesmo com os índices
  `LOCAL`. Sem partição, a retenção vira `DELETE` em lotes, com o custo descrito acima.

## Estatísticas

As preferências ficam no próprio esquema (`050_statistics.sql`) e valem para toda coleta,
inclusive a automática da janela de manutenção:

- **`ledger` e `cdr` com `INCREMENTAL`**: as estatísticas globais saem das sinopses por
  partição, e cada coleta lê só as partições que mudaram, não o histórico inteiro.
- **Histograma de frequência em `reservation.status`**: reservas fechadas (guardadas 7 dias)
  são a grande maioria; sem histograma o otimizador supõe 1/4 das linhas `ACTIVE` e pode
  preferir full scan para a varredura de expiração em vez de `ix_reservation_status_exp`.

Tabelas voláteis pedem cuidado extra. `reservation` muda de perfil ao longo do dia: a
coleta da madrugada vê pouca reserva ativa, o pico da noite vê muita. Se os planos
oscilarem por isso, colete em horário representativo e trave
(`DBMS_STATS.LOCK_TABLE_STATS`), ou ajuste os números com `DBMS_STATS.SET_TABLE_STATS`.
Partição de intervalo recém-criada nasce sem estatísticas; para consultas no dia corrente,
copie as do dia anterior (`DBMS_STATS.COPY_TABLE_STATS`).

Nunca colete estatísticas de tabela quente no pico publicando direto. Use estatísticas
pendentes: `SET_TABLE_PREFS(..., 'PUBLISH', 'FALSE')`, coleta, teste numa sessão com
`ALTER SESSION SET optimizer_use_pending_statistics = TRUE`, e só então
`DBMS_STATS.PUBLISH_PENDING_STATS`. Mantenha `NO_INVALIDATE` no padrão
(`AUTO_INVALIDATE`) para que os cursores sejam invalidados aos poucos, sem tempestade de
hard parse.

## Índices

| Índice | Atende |
|---|---|
| `pk_balance_bucket (subscriber_id, bucket_id)` | Leitura de todos os buckets do assinante; cobre a FK para `subscriber` |
| `ix_reservation_sub_status (subscriber_id, status)` | FK para `subscriber`; reservas de um assinante sob lock no `abmf_pkg` |
| `ix_reservation_status_exp (status, expires_at) COMPRESS 1` | Varredura `status = 'ACTIVE' AND expires_at < :agora` com STOPKEY e sem ordenação; purge das fechadas |
| `ix_reservation_session (session_id)` | CCR-U/CCR-T e Nchf update/release localizam as reservas da sessão |
| `pk_reservation_alloc (reservation_id, bucket_id)` | Alocações de uma reserva; cobre a FK para `reservation` |
| `ix_resalloc_bucket (subscriber_id, bucket_id)` | FK para `balance_bucket` |
| `ix_ledger_sub_created`, `ix_cdr_sub_created` (LOCAL) | Extrato e histórico de uso por assinante e período |
| `ix_ledger_session`, `ix_cdr_session` (LOCAL) | Conciliação CDR × ledger por sessão |

- Toda FK tem índice com as colunas da FK na frente. Sem ele, um `DELETE` ou mudança de
  chave no pai trava a tabela filha inteira (`enq: TM - contention`).
- Cada índice custa redo, undo e mudança de bloco em todo insert do caminho de cobrança;
  o conjunto é o mínimo para os acessos existentes. Antes de criar outro, confira o uso
  real com `index_usage.sql`; antes de remover, deixe `INVISIBLE` e observe um ciclo de
  negócio completo.
- Mudança de `status` em `reservation` move a entrada em `ix_reservation_status_exp`
  (delete + insert no índice): é o preço da varredura barata.
- `ledger_id` crescente concentra inserts no bloco folha mais à direita do índice da PK.
  Em instância única com cache de identidade isso é aceitável; em RAC ou com concorrência
  muito alta aparece como `buffer busy waits` / `gc buffer busy` no índice, e as saídas são
  particionar o índice global por hash ou usar chave com prefixo de instância. Índice
  reverso resolve a disputa mas perde range scan.
- `COMPRESS 1` é compressão de prefixo, recurso básico. Advanced Index Compression e
  compressão de tabela OLTP exigem a opção Advanced Compression e não são usadas.

## Housekeeping: `abmf_pkg` e o job

| Rotina | O que faz |
|---|---|
| `expire_reservations(p_batch_size => 500)` | Reservas `ACTIVE` vencidas: devolve `units` de cada alocação a `balance_bucket.reserved` (nunca abaixo de 0), marca `EXPIRED`, incrementa `subscriber.version`, grava no `ledger` uma linha por alocação (`reason = 'EXPIRY'`, `delta = 0`, `service_units` liberadas). Commit por lote; devolve a quantidade |
| `purge_closed_reservations(p_older_than_days => 7)` | Apaga reservas `COMMITTED`, `RELEASED` e `EXPIRED` (e alocações) vencidas há mais de N dias, em lotes de 1000 com commit por lote |
| `run_housekeeping` | As duas, nessa ordem; resumo via `DBMS_OUTPUT` |

- `p_batch_size` limita por quanto tempo um lote segura linhas de assinantes. Se muitas
  reservas vencem de uma vez (queda de um nó com milhares de sessões) e a latência do CCR
  importa mais que a vazão da varredura, reduza para 50-100.
- Um assinante com erro (dado corrompido, violação de constraint) volta ao savepoint e não
  impede os demais; ao final a função levanta ORA-20010 com o primeiro erro, para a falha
  aparecer no histórico do job em vez de ser engolida.
- Instrumentação: `MODULE = OCS_HOUSEKEEPING`, `ACTION = EXPIRE_RESERVATIONS` ou
  `PURGE_RESERVATIONS`, `CLIENT_INFO` com os contadores em andamento. Aparece em
  `v$session`, ASH, AWR e `sessions_by_module.sql`.
- Job `OCS_HOUSEKEEPING` (`040_scheduler.sql`) a cada minuto. Exige `CREATE JOB`; sem o
  privilégio, o script registra o motivo e segue, e a expiração fica com o sweeper da
  aplicação. Para ativar: `GRANT CREATE JOB TO ocs;` (como DBA) e reaplicar
  `040_scheduler.sql`. O job tem a vantagem de funcionar mesmo com todos os nós do OCS
  fora.

```sql
SELECT job_name, enabled, state, last_start_date, last_run_duration, failure_count
  FROM user_scheduler_jobs
 WHERE job_name = 'OCS_HOUSEKEEPING'
/
SELECT log_date, status, error#, run_duration, output
  FROM user_scheduler_job_run_details
 WHERE job_name = 'OCS_HOUSEKEEPING'
 ORDER BY log_date DESC
 FETCH FIRST 10 ROWS ONLY
/
```

## Licenciamento

| Recurso | Licença | Onde aparece aqui |
|---|---|---|
| ASH (`V$ACTIVE_SESSION_HISTORY`), AWR (`DBA_HIST_*`), ADDM | Diagnostics Pack, opção paga do Enterprise Edition | `wait_events_ash.sql`, `awr_top_events.sql`, `sql_plan_changes.sql` |
| SQL Tuning Advisor, SQL Monitor | Tuning Pack (exige Diagnostics Pack) | Não usado |
| Particionamento | Opção paga do Enterprise Edition; incluído no Oracle Database Free | `ledger`, `cdr` (com fallback) |
| Advanced Compression | Opção paga | Não usado (só `COMPRESS` de prefixo, que é básico) |
| `V$` (`V$SQL`, `V$SESSION`, `V$SYSTEM_EVENT`, `V$SEGMENT_STATISTICS`), `DBMS_XPLAN.DISPLAY_CURSOR`, Index Usage Tracking, `DBMS_SCHEDULER`, `DBMS_STATS` | Incluídos | Demais consultas e o esquema |

Consultar `DBA_HIST_*` ou `V$ACTIVE_SESSION_HISTORY` já conta como uso do pack. Em banco
sem a licença, rode o `ocs-oracle-doctor` com `--no-diag-pack`, e mantenha
`CONTROL_MANAGEMENT_PACK_ACCESS = NONE` para evitar uso acidental. A alternativa gratuita
ao AWR é o Statspack.

## Como aplicar

Banco local igual ao do CI:

```bash
export OCS_ORACLE_PASSWORD='senha-local'
docker run -d --name ocs-oracle -p 1521:1521 \
  -e ORACLE_RANDOM_PASSWORD=yes -e APP_USER=ocs -e APP_USER_PASSWORD="$OCS_ORACLE_PASSWORD" \
  gvenzl/oracle-free:23-slim

ocs-oracle-schema apply --dsn localhost:1521/FREEPDB1 --user ocs --password-env OCS_ORACLE_PASSWORD
```

O aplicador executa `db/oracle/schema/*.sql` em ordem lexicográfica, uma instrução por
bloco terminado em `/`. Os scripts partem de um esquema vazio (não são reexecutáveis); para
recomeçar, recrie o usuário ou o contêiner.

Com SQLcl ou SQL*Plus (os arquivos não trazem `SET` nem `WHENEVER`; defina na sessão):

```sql
-- sql ocs@localhost:1521/FREEPDB1
WHENEVER SQLERROR EXIT SQL.SQLCODE
SET SERVEROUTPUT ON
@db/oracle/schema/010_tables.sql
@db/oracle/schema/020_indexes.sql
@db/oracle/schema/030_abmf_pkg.sql
@db/oracle/schema/040_scheduler.sql
@db/oracle/schema/050_statistics.sql
@db/oracle/schema/090_seed_demo.sql
```

Para o diagnóstico, prefira um usuário de monitoração separado em vez de dar privilégios
de dicionário ao usuário da aplicação:

```sql
-- como DBA, no PDB
CREATE USER ocs_monitor IDENTIFIED BY "<defina>";
GRANT CREATE SESSION, SELECT_CATALOG_ROLE TO ocs_monitor;
GRANT SELECT ON ocs.reservation TO ocs_monitor;
```

`stale_reservations.sql` lê a tabela da aplicação sem prefixo de esquema: com o usuário de
monitoração, rode antes `ALTER SESSION SET CURRENT_SCHEMA = ocs`.

## Troubleshooting: sintoma → consulta

Todas em `troubleshooting/`. As sete primeiras são executadas pelo
`ocs-oracle-doctor --dsn DSN --user USER [--password-env VAR] [--no-diag-pack] [--out FILE]`;
as demais são para uso direto.

| Sintoma | Consulta | O que procurar |
|---|---|---|
| Latência do CCR subiu; o banco é suspeito | `wait_events_ash.sql` (Diagnostics Pack) | Qual evento domina o DB time nos últimos 15 min: `log file sync`, `enq: TX - row lock contention`, `buffer busy waits`, CPU, I/O |
| Idem, sem Diagnostics Pack | `log_file_sync.sql`, `blocking_sessions.sql`, `top_sql_elapsed.sql` | Mesmas perguntas via `V$` |
| Todos os CCRs lentos ao mesmo tempo | `log_file_sync.sql` | `log file sync` alto; comparar com `log file parallel write` |
| Lentidão só em algumas contas; 5012 por retries esgotados | `blocking_sessions.sql`, `hot_segments.sql` | Árvore de bloqueio em `SUBSCRIBER`/`BALANCE_BUCKET`; `row lock waits` concentrado num segmento |
| Lentidão depois de deploy ou de coleta de estatísticas | `top_sql_elapsed.sql`, `sql_plan_changes.sql`, `plan_for_sql_id.sql` | Mesmo SQL_ID com outro PLAN_HASH_VALUE; E-Rows × A-Rows divergentes |
| `buffer busy waits` / ITL | `hot_segments.sql` | `ITL waits` ou `buffer busy waits` por segmento |
| Erros ORA-016xx, CDR parado na virada do dia | `tablespace_usage.sql` | USED_PCT perto de 100 com MAX_MB já considerando autoextend |
| Saldo "preso", `OCSReservationExpirySpike` | `stale_reservations.sql` | Linha `ACTIVE` com CNT alto ou OLDEST_EXPIRES_AT antigo; depois o estado do job |
| Qual componente está ocupando o banco | `sessions_by_module.sql` | Sessões por MODULE/ACTION e o que estão fazendo |
| Trocas de log frequentes, lote pesado | `redo_generation.sql` | Trocas por hora; sessões com muito redo ou commit linha a linha |
| Análise de uma janela passada | `awr_top_events.sql` (Diagnostics Pack) | Top eventos entre dois snapshots |
| Revisão de índices | `index_usage.sql` | Índices sem uso que não sustentam PK, UK ou FK |

Árvore de decisão completa, mitigações seguras e o que não fazer em produção:
[`docs/runbooks/oracle-performance.md`](../../docs/runbooks/oracle-performance.md).
