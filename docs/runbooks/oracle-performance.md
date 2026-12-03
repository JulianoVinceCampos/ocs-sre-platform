# Runbook: latência de CCR alta por causa do banco Oracle

## Quando usar

Sem alerta próprio. Entrada a partir de [`ocs-high-latency.md`](ocs-high-latency.md)
(`OCSLatencyBudgetBurnFast`, `OCSLatencyBudgetBurnSlow`, `OCSHighLatencyP99`) ou de
[`ocs-slo-burn.md`](ocs-slo-burn.md) (5012 em excesso) quando o OCS roda com
`OCS_STORE=oracle` (`ocs_build_info{store="oracle"}`). Esquema, decisões de projeto e
consultas: [`db/oracle/README.md`](../../db/oracle/README.md).

## Impacto

Cada CCR que debita faz uma transação curta com `COMMIT` no Oracle. Tudo o que o banco
demora entra inteiro na latência do CCA: o SLI conta CCR respondido em até 50 ms
(`le="0.05"`). Acima do timeout do cliente (PGW/SMF, tipicamente Tx de alguns segundos) o
cliente aplica o Credit-Control-Failure-Handling: `CONTINUE` libera tráfego sem cobrança
(vazamento de receita), `TERMINATE` derruba sessões (impacto direto no assinante).

## Primeiros 5 minutos

- [ ] Confirmar que é o banco (seção 1): latência sobe em todos os pods ao mesmo tempo e o
      DB time por CCR sobe junto.
- [ ] Rodar o doctor e guardar o relatório (é a evidência do incidente):

```bash
ocs-oracle-doctor --dsn "$OCS_ORACLE_DSN" --user "$OCS_ORACLE_USER" \
  --password-env OCS_ORACLE_PASSWORD --no-diag-pack --out doctor-$(date -u +%Y%m%dT%H%MZ).md
```

  Use `--no-diag-pack` sempre que o banco não tiver licença do Diagnostics Pack (ele deixa
  de consultar ASH/AWR). Com a licença, rode sem a flag para ter `wait_events_ash.sql`.
- [ ] Ler o evento dominante e seguir o ramo da árvore (seção 2).
- [ ] Antes de qualquer mitigação, anotar SID, SERIAL#, MODULE, SQL_ID e horário (UTC) do
      que vai ser mexido.

## 1. Triagem: é o banco?

Latência de CCR alta tem muitas causas fora do banco (CPU estrangulada no pod, rede até o
cliente Diameter, DRA). O teste é comparar a latência do CCR com o tempo que o banco
gastou por CCR no mesmo intervalo.

```promql
# p50 e p99 do CCR, por pod
histogram_quantile(0.99, sum by (le, instance) (rate(ocs_diameter_request_duration_seconds_bucket{command="CCR"}[5m])))
histogram_quantile(0.50, sum by (le, instance) (rate(ocs_diameter_request_duration_seconds_bucket{command="CCR"}[5m])))
# CCRs por segundo (denominador do DB time por CCR)
sum(rate(ocs_diameter_requests_total{command="CCR"}[5m]))
```

```sql
-- DB time e DB CPU acumulados (microssegundos). Rodar duas vezes com 60 s de intervalo.
SELECT stat_name, value
  FROM v$sys_time_model
 WHERE stat_name IN ('DB time', 'DB CPU')
/
```

- ΔDB time / 60 s = sessões ativas médias (AAS). ΔDB time / (CCR/s × 60 s) = tempo de
  banco por CCR.
- **É o banco** quando o tempo de banco por CCR acompanha a subida do p50/p99 e todos os
  pods pioram juntos. ΔDB time muito maior que ΔDB CPU = sessões esperando (lock, commit,
  I/O): siga a árvore.
- **Não é o banco** quando o tempo de banco por CCR fica estável enquanto a latência sobe,
  ou quando só um pod piora: volte para `ocs-high-latency.md` (CPU throttling, rede, DRA).
- O banco é compartilhado com outro sistema? Uma AAS alta vinda de outro MODULE aparece em
  `sessions_by_module.sql`.

## 2. Árvore de decisão

```mermaid
flowchart TD
    A[DB time por CCR subiu junto com a latência] --> B{Evento dominante<br/>wait_events_ash.sql ou<br/>log_file_sync + blocking_sessions}
    B -->|log file sync / Commit| C[3.1 Latência de commit]
    B -->|enq: TX - row lock contention| D[3.2 Conta quente e bloqueios]
    B -->|buffer busy waits / enq: TX - allocate ITL entry| E[3.3 Blocos quentes e ITL]
    B -->|CPU ou db file sequential read com SQL específico| F{Mesmo SQL_ID com plano novo?}
    F -->|sim| G[3.4 Regressão de plano]
    F -->|não, estimativas erradas| H[3.5 Estatísticas desatualizadas]
    B -->|erros ORA-016xx, log file switch archiving needed| I[3.6 Espaço]
    A --> J{Saldo preso, OCSReservationExpirySpike?}
    J -->|sim| K[3.7 Reservas que não expiram]
```

## 3. Ramos

### 3.1 `log file sync` (latência de commit)

**Rodar.** `log_file_sync.sql` duas vezes com 5 min de intervalo (os valores são
acumulados desde o startup; compare a diferença), `redo_generation.sql`.

**Procurar.**

| Sinal | Leitura |
|---|---|
| `log file sync` médio acima de 2 ms | Já consome parte visível do orçamento de 50 ms |
| `log file sync` ≈ `log file parallel write` | Gravação do redo está lenta: armazenamento, vizinho barulhento, backup no mesmo storage, Data Guard síncrono (espera `SYNC Remote Write`) |
| `log file sync` ≫ `log file parallel write` | LGWR não é escalonado a tempo (CPU saturada no servidor) ou excesso de commits |
| `log file switch (checkpoint incomplete)` ou mais de ~4 trocas de log por hora | Redo logs pequenos ou poucos grupos |
| `log file switch (archiving needed)` | Archiver parado, quase sempre FRA cheia (ver 3.6): congela todos os commits |
| Sessão com milhares de commits e poucos KB de redo por commit fora do caminho do CCR | Lote comitando linha a linha |

**Mitigação segura.**

1. Lote concorrente (purge, carga, ajuste em massa, RMAN): pausar ou reagendar. Job do
   próprio OCS: `EXEC DBMS_SCHEDULER.DISABLE('OCS_HOUSEKEEPING')`; a expiração continua no
   sweeper da aplicação.
2. Storage: acionar o time de armazenamento com o `log file parallel write` e o `iostat -x`
   do volume de redo (await e utilização).
3. Redo pequeno: adicionar grupos maiores online
   (`ALTER DATABASE ADD LOGFILE GROUP ... SIZE ...`) e remover os antigos quando estiverem
   `INACTIVE` em `v$log`. Mudança planejada, não no meio do pico se puder esperar.
4. CPU saturada: reduzir a carga não essencial no servidor de banco antes de mexer no LGWR.

**Não fazer em produção.**

- `COMMIT_WAIT = NOWAIT` ou `COMMIT_LOGGING = BATCH` no sistema: o débito deixa de ser
  durável no COMMIT; uma queda da instância perde débitos já confirmados ao cliente.
- Parâmetros ocultos (`_...`) sem orientação do suporte Oracle.
- Desligar o Data Guard síncrono sem a decisão de RPO do dono do serviço.
- `ALTER SYSTEM SWITCH LOGFILE` em laço para "aliviar".

### 3.2 `enq: TX - row lock contention` (conta quente e bloqueios)

**Rodar.** `blocking_sessions.sql`, `hot_segments.sql`, `sessions_by_module.sql`.

Para descobrir qual assinante está quente (a linha que os waiters querem):

```sql
SELECT s.sid, s.blocking_session, o.object_name,
       DBMS_ROWID.ROWID_CREATE(1, o.data_object_id, s.row_wait_file#,
                               s.row_wait_block#, s.row_wait_row#) AS rid
  FROM v$session s
  JOIN all_objects o ON o.object_id = s.row_wait_obj#
 WHERE s.event = 'enq: TX - row lock contention'
/
-- com o ROWID acima, na tabela indicada em OBJECT_NAME
SELECT subscriber_id FROM subscriber WHERE ROWID = '&rid'
/
```

(`ROWID_CREATE` espera o número relativo do arquivo. Ele coincide com `row_wait_file#` na
maioria dos bancos (tablespaces smallfile, menos de 1023 datafiles); em tablespace bigfile
o relativo é 1024.)

**Procurar.**

| Bloqueador raiz (LVL 1) | Leitura |
|---|---|
| `ACTIVE`, MODULE da aplicação, sempre o mesmo `SUBSCRIBER`/`BALANCE_BUCKET` | Conta quente: muitos CCRs na mesma carteira (família, corporativa, M2M) |
| `INACTIVE` com EVENT `SQL*Net message from client` | Cliente com transação aberta entre chamadas: caminho de erro sem rollback, pool devolvendo conexão suja, depuração. O banco está certo; o problema está no pod dono da sessão |
| MODULE `OCS_HOUSEKEEPING` | Lote de expiração segurando assinantes por tempo demais |
| Sessão de lote/ad hoc de outra origem | Ajuste manual ou carga rodando em horário de pico |

**Mitigação segura.**

1. Conta quente: confirmar o `subscriber_id` e o padrão (quantas sessões simultâneas).
   No curto prazo, aumentar a cota concedida para essa conta reduz débitos por sessão
   (decisão com o dono do produto). Estrutural: sub-saldos ou agregado da carteira
   compartilhada (`db/oracle/README.md`, "O problema da conta quente").
2. Sessão `INACTIVE` segurando lock: identificar o pod pelo `MACHINE`/`PROGRAM` em
   `v$session` e reiniciar o pod de forma ordenada (drena as sessões Diameter). Se não der
   para esperar, encerrar **apenas essa** sessão:
   `ALTER SYSTEM KILL SESSION 'sid,serial#' IMMEDIATE`. O débito não comitado é desfeito;
   como o CCA só deve sair depois do COMMIT, aquele débito ainda não foi confirmado ao
   cliente, que repete o CCR. Confira nos logs (`event=ccr.processed` do Session-Id) antes
   de assumir.
3. `OCS_HOUSEKEEPING` bloqueando: reduzir o lote (`abmf_pkg.expire_reservations` com
   `p_batch_size => 50`) ou desabilitar o job temporariamente; ele usa `SKIP LOCKED` e
   nunca espera pela aplicação, então o bloqueio é o lote segurando assinantes até o
   commit.

**Não fazer em produção.**

- Matar a sessão bloqueadora sem saber o que ela é. Uma transação grande morta faz
  rollback segurando os mesmos locks, e o rollback pode durar tanto quanto ela já rodou.
- Aumentar o pool de conexões: mais sessões na fila da mesma linha.
- Trocar o protocolo de lock da aplicação (`NOWAIT`, outra ordem de locks) durante o
  incidente; a ordem assinante → buckets é o que evita deadlock.

### 3.3 `buffer busy waits` e ITL

**Rodar.** `hot_segments.sql` e a distribuição por classe de bloco (sem Diagnostics Pack):

```sql
SELECT class, count, time
  FROM v$waitstat
 WHERE count > 0
 ORDER BY time DESC
/
```

**Procurar.**

| Sinal | Leitura |
|---|---|
| `ITL waits` em `SUBSCRIBER`, `BALANCE_BUCKET`, `RESERVATION` ou índice | Mais transações simultâneas no mesmo bloco do que slots de ITL; `INITRANS` baixo ou bloco cheio sem espaço para ITL extra |
| `buffer busy waits` no índice da PK do `LEDGER` (classe `data block`) | Inserts concentrados no bloco folha mais à direita (chave crescente da identity) |
| `buffer busy waits` em `SUBSCRIBER`/`BALANCE_BUCKET` | Várias contas quentes no mesmo bloco |
| Classe `segment header` / `undo header` | Disputa de cabeçalho: segmento sem ASSM ou undo subdimensionado |

**Mitigação segura.** Durante o incidente, reduzir a concorrência das fontes não
essenciais (lotes). As correções estruturais são mudanças planejadas, testadas em
homologação e executadas em janela:

- `ALTER TABLE ... INITRANS n` vale só para blocos novos; para os existentes, mover a
  tabela (`ALTER TABLE ... MOVE ONLINE`) e reconstruir índices
  (`ALTER INDEX ... REBUILD ONLINE INITRANS n`). Operações online exigem Enterprise Edition.
- Ponto quente à direita no índice da PK do `ledger`: particionar o índice global por hash.

**Não fazer em produção.** Rebuild de índice ou move de tabela no pico. Índice reverso
"para espalhar": resolve a disputa e perde o range scan que as consultas por período usam.

### 3.4 Regressão de plano

**Rodar.** `top_sql_elapsed.sql` (uma linha por SQL_ID e plano), `sql_plan_changes.sql`
(Diagnostics Pack), `plan_for_sql_id.sql` com o SQL_ID suspeito.

**Procurar.** O mesmo SQL_ID com dois PLAN_HASH_VALUE, o novo com muito mais
BUFFER_GETS_PER_EXEC; no plano, a linha em que E-Rows e A-Rows divergem em ordens de
grandeza. Para comandos do OCS, que leem uma conta por PK, qualquer coisa acima de
dezenas de buffer gets por execução é suspeita.

**Mitigação segura.** Fixar o plano bom com SQL Plan Management (incluído no Enterprise
Edition; carregar do cursor cache não exige Diagnostics Pack, carregar do AWR exige):

```sql
-- como usuário com ADMINISTER SQL MANAGEMENT OBJECT
DECLARE
  l_plans PLS_INTEGER;
BEGIN
  l_plans := DBMS_SPM.LOAD_PLANS_FROM_CURSOR_CACHE(
               sql_id          => '&sql_id',
               plan_hash_value => &plano_bom,
               fixed           => 'YES');
  DBMS_OUTPUT.PUT_LINE('planos carregados: ' || l_plans);
END;
/
```

A baseline vale no próximo hard parse. Se o cursor ruim continuar em uso, o DBA invalida
só ele (`DBMS_SHARED_POOL.PURGE` com endereço e hash do cursor em `v$sqlarea`). Depois,
encontre a causa (estatística nova, bind peeking com valor atípico, índice alterado) e
deixe a baseline evoluir com `DBMS_SPM.EVOLVE` ou remova-a quando a causa estiver
resolvida.

**Não fazer em produção.** `ALTER SYSTEM FLUSH SHARED_POOL` no pico (hard parse de todos os
comandos ao mesmo tempo, contenção de library cache). Colocar hints no código da
aplicação durante o incidente. Coletar estatísticas "para ver se resolve".

### 3.5 Estatísticas desatualizadas

**Rodar.**

```sql
-- como DBA, para refletir o DML recente nas colunas de staleness:
-- EXEC DBMS_STATS.FLUSH_DATABASE_MONITORING_INFO
SELECT table_name, partition_name, num_rows, last_analyzed, stale_stats, stattype_locked
  FROM user_tab_statistics
 WHERE table_name IN ('SUBSCRIBER', 'BALANCE_BUCKET', 'RESERVATION',
                      'RESERVATION_ALLOC', 'LEDGER', 'CDR')
 ORDER BY table_name, partition_position NULLS FIRST
/
```

**Procurar.** `STALE_STATS = YES` em `RESERVATION`; partição do dia de `CDR`/`LEDGER` sem
`LAST_ANALYZED`; `NUM_ROWS` muito distante da realidade; no `plan_for_sql_id.sql`,
E-Rows errado na tabela correspondente.

**Mitigação segura.** Estatísticas pendentes, testadas antes de publicar:

```sql
EXEC DBMS_STATS.SET_TABLE_PREFS(USER, 'RESERVATION', 'PUBLISH', 'FALSE')
EXEC DBMS_STATS.GATHER_TABLE_STATS(USER, 'RESERVATION')
ALTER SESSION SET optimizer_use_pending_statistics = TRUE;
-- reexecutar os comandos críticos nesta sessão e comparar os planos (plan_for_sql_id.sql)
EXEC DBMS_STATS.PUBLISH_PENDING_STATS(USER, 'RESERVATION')
EXEC DBMS_STATS.SET_TABLE_PREFS(USER, 'RESERVATION', 'PUBLISH', 'TRUE')
```

Para a partição nova sem estatísticas: copiar as da partição anterior
(`DBMS_STATS.COPY_TABLE_STATS`). Fora do pico sempre que possível.

**Não fazer em produção.** Coleta de esquema inteiro no pico, ou com
`no_invalidate => FALSE` (invalida todos os cursores de uma vez: tempestade de hard parse).
Apagar estatísticas. Fixar `estimate_percent` baixo (o padrão `AUTO_SAMPLE_SIZE` é mais
rápido e mais preciso).

### 3.6 Espaço: tablespace ou FRA cheia

**Rodar.** `tablespace_usage.sql`; no alert log, ORA-01653/01654/01688 (segmento não
estende) ou ORA-00257 (archiver parado). Para a FRA:

```sql
SELECT name, ROUND(space_limit / 1048576) AS limit_mb,
       ROUND(space_used / 1048576) AS used_mb, space_reclaimable
  FROM v$recovery_file_dest
/
```

**Procurar.** USED_PCT acima de 95 (MAX_MB já considera autoextend até MAXSIZE). Falha
concentrada logo após 00:00 UTC: a partição diária nova do `cdr` não conseguiu alocar
extent (`cdr-pipeline-stalled.md`). Espera `log file switch (archiving needed)` com FRA
cheia: todos os commits param.

**Mitigação segura.**

1. Dar espaço: `ALTER TABLESPACE <ts> ADD DATAFILE SIZE 1G AUTOEXTEND ON NEXT 256M MAXSIZE 32G`
   (com OMF; sem OMF, informe o caminho) ou aumentar o MAXSIZE do datafile existente.
2. FRA: liberar com o RMAN (backup e remoção de archivelogs já copiados, segundo a
   política de retenção) ou aumentar `DB_RECOVERY_FILE_DEST_SIZE` se houver disco.
3. Depois, retenção: `DROP PARTITION` das partições de `cdr` além do prazo, só depois de
   confirmar que foram exportadas e faturadas (`db/oracle/README.md`).

**Não fazer em produção.** `DELETE` em massa de CDRs para liberar espaço: não devolve
espaço ao tablespace (fica abaixo da HWM do segmento), gera redo e disputa com os débitos.
Apagar archivelogs pelo sistema operacional. Desligar o modo ARCHIVELOG.

### 3.7 Reservas que não expiram

**Rodar.** `stale_reservations.sql` e o estado do job:

```sql
SELECT job_name, enabled, state, last_start_date, last_run_duration, failure_count
  FROM user_scheduler_jobs
 WHERE job_name = 'OCS_HOUSEKEEPING'
/
SELECT log_date, status, error#, additional_info
  FROM user_scheduler_job_run_details
 WHERE job_name = 'OCS_HOUSEKEEPING'
 ORDER BY log_date DESC
 FETCH FIRST 10 ROWS ONLY
/
```

**Procurar.**

| Sinal | Leitura |
|---|---|
| Linha `ACTIVE` com CNT alto e OLDEST_EXPIRES_AT de minutos ou horas atrás | Nem o job nem o sweeper da aplicação estão expirando |
| Job inexistente | O usuário não tem `CREATE JOB`; a expiração depende só do sweeper da aplicação (pods no ar?) |
| `ENABLED = FALSE` ou `FAILURE_COUNT` crescendo | Job desabilitado ou falhando; ver `ERROR#` |
| ORA-20010 no histórico | Falha parcial: o restante foi expirado; a mensagem traz o assinante e o primeiro erro |
| Sessão `OCS_HOUSEKEEPING` presa em `sessions_by_module.sql` | Varredura esperando algo fora do protocolo de locks; ver `blocking_sessions.sql` |
| OLDEST_EXPIRES_AT no futuro do relógio dos pods | Relógio do banco ou dos pods fora de NTP (tudo é UTC) |

**Mitigação segura.** Rodar a expiração manualmente, com lote pequeno:

```sql
SET SERVEROUTPUT ON
DECLARE
  l_expired PLS_INTEGER;
BEGIN
  l_expired := abmf_pkg.expire_reservations(p_batch_size => 100);
  DBMS_OUTPUT.PUT_LINE('expiradas: ' || l_expired);
END;
/
```

Reabilitar o job (`EXEC DBMS_SCHEDULER.ENABLE('OCS_HOUSEKEEPING')`) depois de corrigir a
causa; se faltar `CREATE JOB`, conceder e reaplicar `db/oracle/schema/040_scheduler.sql`.
Assinante citado no ORA-20010: corrigir o dado com o dono do produto e rodar de novo.

**Não fazer em produção.** `UPDATE reservation SET status = 'EXPIRED'` direto: o
`balance_bucket.reserved` continua inflado e o saldo fica preso para sempre, sem linha no
ledger. Zerar `reserved` à mão: perde a rastreabilidade e quebra a conciliação. Sempre
pelo `abmf_pkg`.

## 4. Escalonamento

| Situação | Para quem |
|---|---|
| Qualquer ação de DBA (kill de sessão, SPM, estatísticas, espaço, redo) | DBA de plantão |
| `log file parallel write` alto, latência de volume | Time de armazenamento, com o relatório do doctor |
| Conta quente recorrente | Dono do produto (cota por conta, modelagem de carteira compartilhada) |
| Bloqueador `INACTIVE` vindo de pod do OCS | Time da aplicação (caminho sem rollback, pool) |
| Erro interno (ORA-00600/ORA-07445) no alert log | DBA abre chamado no suporte Oracle; não reiniciar a instância sem ele |

## 5. Verificação e encerramento

- p99 do CCR abaixo de 50 ms por 30 min e burn rate voltando ao normal (`ocs-slo report`).
- `log_file_sync.sql`: média recente (diferença entre duas execuções) abaixo de 1-2 ms.
- `blocking_sessions.sql` sem árvores; `stale_reservations.sql` com `ACTIVE` perto de zero.
- Job `OCS_HOUSEKEEPING` habilitado e com execuções `SUCCEEDED`, se tiver sido mexido.
- Evidências anexadas ao postmortem: relatórios do doctor antes e depois, SQL_IDs e
  planos, horários em UTC, ações executadas e por quem. Com Diagnostics Pack, um relatório
  AWR da janela (`awrrpt.sql`) e o `awr_top_events.sql` entre os snapshots.
