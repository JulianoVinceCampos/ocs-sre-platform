# Runbook: reservas expirando em vez de serem consumidas

## Alerta

| Alerta | Severidade | Condição (resumo de `prometheus-rules.yaml`) |
|---|---|---|
| `OCSReservationExpirySpike` | ticket | Reservas expiradas acima de 5 % dos CCR-I em 15 min, ou mais de 0,1 expiração/s sem nenhum CCR-I chegando, por 15 min |

## Como uma reserva deveria terminar

CCR-I reserva (Granted-Service-Unit por Rating-Group), CCR-U informa o uso
(Used-Service-Unit), debita e reserva de novo, CCR-T informa o uso final, debita e libera o
resto. A reserva vence em Validity-Time (600 s) + carência de 30 s. Se nada chegou até lá, o
sweeper de um OCS, ou o job `OCS_HOUSEKEEPING` no Oracle (a cada minuto, chama `abmf_pkg.run_housekeeping`), devolve
o valor ao saldo e grava `reason='EXPIRY'` no ledger. Expiração é a rede de segurança, não o
caminho normal: no laboratório, em regime, a taxa é próxima de zero.

## Impacto

**Cliente.** Enquanto a reserva não vence, o saldo fica preso. Assinante com saldo baixo
recebe concessão reduzida com Final-Unit-Indication ou 4012, e o SLI conta isso como
resposta correta (`docs/sre/slo-policy.md`, seção 2.4). Cliente reclama de "crédito sumido"
que volta 10 min depois.

**Receita.** A expiração devolve o valor reservado inteiro. O que o usuário consumiu e não
foi reportado (CCR-U ou CCR-T que não chegou) nunca é cobrado. Teto por reserva perdida: a
cota concedida, 10 MiB no RG 100 (R$ 0,40 no preço `home/peak`) ou 300 s de voz no RG 300
(R$ 7,45 no `home/peak`).

**CDR.** Sessão sem CCR-T é encerrada pelo OCS que a conhece após 2 × Validity-Time + 30 s
(1.230 s), com CDR de causa `SESSION_TIMEOUT`. Se o pod que a conhecia morreu, não há CDR.

## Primeiros 5 minutos

- [ ] Tamanho: proporção expiradas / CCR-I e tendência (consulta 1).
- [ ] Um pod ou todos? Um cliente (PCEF/SMF) ou todos? (consulta 2 e ledger `EXPIRY` por
      prefixo do Session-Id).
- [ ] Algo derrubou CCR-U/CCR-T no caminho? Falhas no DRA (consulta 4), pod perdido nos
      últimos 15 min (`diameter-peer-down.md`).
- [ ] A expiração está funcionando? `stale_reservations.sql` sem reservas `ACTIVE` vencidas
      há mais de 2 min.

## Diagnóstico

### PromQL

```promql
# 1. proporção de reservas que expiram, por CCR-I (o que o alerta mede)
sum(rate(ocs_reservations_expired_total[15m]))
/
sum(rate(ocs_diameter_requests_total{command="CCR", request_type="INITIAL"}[15m]))

# 2. quem está expirando (no store Oracle, o sweeper de qualquer pod expira reservas de qualquer sessão)
sum by (instance) (increase(ocs_reservations_expired_total[1h]))

# 3. sessões abertas contra fechadas: diferença positiva e sustentada = sessões sumindo sem CCR-T
sum(rate(ocs_diameter_requests_total{command="CCR", request_type="INITIAL", result_code="2001"}[1h]))
-
sum(rate(ocs_diameter_requests_total{command="CCR", request_type="TERMINATION", result_code="2001"}[1h]))

# 4. CCR-U/CCR-T que morreram no DRA
sum by (instance, result) (rate(dra_requests_total{result!="routed"}[15m]))

# 5. sessões encerradas por inatividade (o cliente parou de falar)
sum by (cause) (rate(ocs_cdr_records_total[1h]))

# 6. reservas e sessões ativas por pod. No store Oracle o gauge de reservas tende a refletir
#    o banco inteiro: compare os pods antes de somar
ocs_active_reservations
ocs_active_sessions

# 7. retransmissões do cliente (flag T) detectadas como duplicata
rate(ocs_duplicate_requests_total[15m])
```

### Logs e ledger

O evento `reservation.expired` é agregado por varredura (só traz `count`); serve para medir,
não para identificar sessões. O detalhe por sessão está no ledger: cada reserva devolvida
gera uma linha com `reason` `EXPIRY`, `session_id` e `rating_group`.

O Session-Id começa com a identidade Diameter de quem criou a sessão (RFC 6733:
`<DiameterIdentity>;<alto>;<baixo>`), então o prefixo aponta o PCEF/SMF responsável.

```bash
# expirações por pod na última hora
for p in ocs-0 ocs-1 ocs-2; do
  echo "$p $(kubectl -n ocs logs "$p" --since=1h \
    | jq -sR '[split("\n")[] | fromjson? | select(.event=="reservation.expired") | .count] | add // 0')"
done

# store memory: expirações por cliente de origem e por RG, a partir do ledger das 2 últimas horas
for p in ocs-0 ocs-1 ocs-2; do
  kubectl -n ocs exec "$p" -- sh -c 'ls -t /app/var/ledger/*.jsonl | head -2 | xargs cat'
done | jq -rR 'fromjson? | select(.reason=="EXPIRY") | "\(.session_id | split(";")[0]) rg=\(.rating_group)"' \
  | sort | uniq -c | sort -rn | head

# história de uma sessão expirada no ledger: quando foi o último uso reportado?
SID='<session_id de uma linha EXPIRY>'
for p in ocs-0 ocs-1 ocs-2; do
  kubectl -n ocs exec "$p" -- sh -c 'ls -t /app/var/ledger/*.jsonl | head -2 | xargs cat'
done | jq -cR --arg sid "$SID" 'fromjson? | select(.session_id==$sid) | {ts, reason, rating_group, delta, service_units}'
```

Débitos (`DEBIT`) regulares e depois só `EXPIRY`: o cliente parou de reportar. Nenhum `DEBIT`:
a sessão morreu logo depois do CCR-I. Os logs `ccr.processed` ajudam pouco aqui: com nível
INFO só registram respostas diferentes de 2001; se houver um erro antes do silêncio, ele
aparece lá.

### Oracle (store `oracle`)

```bash
ocs-oracle-doctor --dsn "$OCS_ORACLE_DSN" --user "$OCS_ORACLE_USER" --password-env OCS_ORACLE_PASSWORD --out doctor.md
```

Na seção `stale_reservations.sql` (STATUS, CNT, OLDEST_EXPIRES_AT): reservas `ACTIVE` com
OLDEST_EXPIRES_AT minutos no passado significam que **nem os sweepers nem o job** estão
expirando. Consultas diretas no SQL*Plus ou SQLcl:

```sql
-- o job de expiração está habilitado e rodando?
SELECT job_name, enabled, state, last_start_date, failure_count
  FROM user_scheduler_jobs
 WHERE job_name = 'OCS_HOUSEKEEPING'
/
-- últimas execuções e erros
SELECT log_date, status, error#, run_duration, additional_info
  FROM user_scheduler_job_run_details
 WHERE job_name = 'OCS_HOUSEKEEPING'
 ORDER BY log_date DESC
 FETCH FIRST 10 ROWS ONLY
/
-- relógio do banco (UTC) para comparar com o dos pods
SELECT SYS_EXTRACT_UTC(SYSTIMESTAMP) FROM dual
/
-- composição do ledger na última hora
SELECT reason, COUNT(*) AS linhas, SUM(service_units) AS unidades
  FROM ledger
 WHERE created_at > SYS_EXTRACT_UTC(SYSTIMESTAMP) - INTERVAL '1' HOUR
 GROUP BY reason
/
-- expirações por cliente de origem (prefixo do Session-Id) e Rating-Group
SELECT REGEXP_SUBSTR(session_id, '^[^;]+') AS origem, rating_group, COUNT(*) AS linhas
  FROM ledger
 WHERE reason = 'EXPIRY'
   AND created_at > SYS_EXTRACT_UTC(SYSTIMESTAMP) - INTERVAL '1' HOUR
 GROUP BY REGEXP_SUBSTR(session_id, '^[^;]+'), rating_group
 ORDER BY 3 DESC
/
```

```bash
kubectl -n ocs exec ocs-0 -- date -u +%Y-%m-%dT%H:%M:%S.%N
```

### Causas e assinaturas

| Causa | Assinatura | Próximo passo |
|---|---|---|
| PCEF/SMF reiniciou ou perdeu sessões | Expirações concentradas num prefixo de Session-Id; `SESSION_TIMEOUT` subindo 10 a 20 min depois | Time de core de pacotes; não há o que corrigir do nosso lado |
| CCR-U/CCR-T perdidos no DRA | `dra_requests_total{result=~"timeout\|no_upstream"}` no mesmo período | `diameter-peer-down.md` |
| Pod OCS perdido | Pico de expirações 630 s depois da queda de um `ocs-N` | Efeito esperado (game day de 15/10); confirmar que todas expiraram |
| Cliente não respeita Validity-Time | Sessões de pouco tráfego (IoT, M2M) com reserva vencendo enquanto a sessão está viva; na captura, nenhum CCR-U com `diameter.Reporting-Reason == 4` (VALIDITY_TIME) | Time de core; avaliar Validity-Time maior por plano |
| Relógio adiantado no host do banco | Reservas expiram antes de 630 s; diferença entre `SYS_EXTRACT_UTC(SYSTIMESTAMP)` e `date -u` do pod acima da carência de 30 s | Time de plataforma/DBA: NTP |
| Expiração parada | `stale_reservations.sql` com `ACTIVE` vencidas há minutos; job desabilitado ou com falhas | Mitigação 2 |

## Mitigação (do menor para o maior risco)

| # | Ação | Quando | Custo e risco |
|---|---|---|---|
| 1 | Acionar o dono do cliente que parou de reportar | Expirações concentradas num PCEF/SMF | Nenhum do nosso lado |
| 2 | Rodar a expiração e religar o job: `DECLARE n PLS_INTEGER; BEGIN n := abmf_pkg.expire_reservations(p_batch_size => 5000); DBMS_OUTPUT.PUT_LINE(n); END;` e `DBMS_SCHEDULER.ENABLE('OCS_HOUSEKEEPING')` | Job parado, reservas vencidas presas | Baixo: é o mesmo caminho de código do job, com ledger `EXPIRY` |
| 3 | Corrigir o relógio (NTP) | Diferença de relógio acima da carência | Baixo, mas exige o time de plataforma ou o DBA |
| 4 | Ajustar `OCS_VALIDITY_TIME` | Cliente que não respeita Validity-Time | Maior: mais saldo preso em queda de pod e mais tempo até devolver. Menor: mais CCR-U. Reinicia os pods (sessões perdidas) |

**Nunca** altere linhas de `reservation` ou `balance_bucket` à mão. Um `UPDATE` direto não
grava ledger (o saldo deixa de ser explicável pela trilha de auditoria), não incrementa `subscriber.version` (um OCS em
voo sobrescreve a correção pelo controle otimista) e pode violar o CHECK
`reserved <= amount`. A devolução manual é sempre via `abmf_pkg.expire_reservations`.

## Escalonamento

| Situação | Quem |
|---|---|
| Cliente específico parou de reportar | Time de core de pacotes |
| Job de expiração ou relógio do banco | DBA de plantão |
| Volume de saldo preso afetando muitos clientes (atendimento recebendo reclamações) | IC; tratar como SEV2 |
| Divergência de receita após o evento | Revenue assurance |

## Verificação da recuperação

- [ ] Proporção da consulta 1 abaixo de 1 % por 1 h.
- [ ] `stale_reservations.sql` sem reservas `ACTIVE` com OLDEST_EXPIRES_AT mais de 2 min no
      passado.
- [ ] Ledger com linhas `EXPIRY` compatíveis com o número de reservas devolvidas.
- [ ] Conciliação do período executada (`README.md`, seção "Conciliação com `ocs-ra`");
      `ledger_only_count` (débito sem CDR) explicado por sessões perdidas registradas no
      incidente.
