# Runbook: pipeline de CDR parado

## Alerta

| Alerta | Severidade | Condição (resumo de `prometheus-rules.yaml`) |
|---|---|---|
| `OCSCDRPipelineStalled` | page | Num pod: zero CDRs em 15 min (`ocs_cdr_records_total`), com sessões ativas e CCR-T/CCR-EVENT respondidos 2001 no mesmo período, por 10 min |

## O que o alerta pega e o que não pega

Leia antes de confiar no silêncio deste alerta. O gravador de CDR (`src/ocs/charging/cdr.py`)
escreve uma linha JSON por registro em `/app/var/cdr/cdr-<nó>-AAAAMMDDHH.jsonl`, um arquivo
por hora UTC, com o arquivo da hora corrente aberto o tempo todo. O contador
`ocs_cdr_records_total` só sobe **depois** que a escrita deu certo.

| Falha | O que acontece no código | Este alerta | O que denuncia |
|---|---|---|---|
| Volume cheio, só leitura ou sem permissão | A escrita levanta exceção no CCR-T (ou no CCR-EVENT); a aplicação Gy responde 5012, registra `event=ccr.failed` e o 5012 **é contado** em `ocs_diameter_requests_total` (`docs/sre/slo-policy.md`, seção 2.4, limitação 6) | **Não dispara**: não há CCR-T 2001 contado | O 5012 queima o orçamento de disponibilidade (`OCSAvailabilityBudgetBurnFast`, `ocs-slo-burn.md`); 5012 em CCR-T e CCR-EVENT concentrado no pod (consulta 3); `ccr.failed` nos logs com `No space left on device`, `Read-only file system` ou `Permission denied` no `exc` |
| Gravador ou métrica com defeito numa versão nova | CCR-T respondido 2001, CDR não emitido ou não contado | Dispara | Versão nova em `ocs_build_info` |
| Sessões encerradas sem nenhum Rating-Group tarifado (CCR-I sem MSCC, por exemplo) | CCR-T 2001 legítimo, sem CDR a gravar | Pode disparar num pod de pouco tráfego | Captura do cliente; não é perda |
| Arquivo da hora corrente apagado ou movido para outro volume por um coletor | O processo continua escrevendo no arquivo aberto, que não está mais no diretório; contador sobe, nenhum erro | **Não dispara** | `/proc/1/fd` com `(deleted)` (comandos abaixo); depois, `ocs-ra` com `ledger_only` e a mediação recebendo menos registros |

A perda que mais importa (volume cheio no meio da noite) aparece primeiro como 5012 em CCR-T,
queima do orçamento de disponibilidade e queima de saldo sem registro, não como esta página.
A consulta 3 tem equivalente no dashboard `OCS / SLO` (painel "Bad answers by result code
and request type", filtrando o pod).

## Por que isto pagina se o cliente não sente nada

O CDR é o registro que vai para mediação, faturamento convergente, revenue assurance,
conciliação de interconexão e roaming, atendimento de contestação e guarda regulatória. Uso
cobrado sem CDR é contestação perdida e lacuna de auditoria. E a perda pode ser
**irreversível**: se o pod for despejado com `emptyDir` (`ocs.persistence.enabled: false`),
o diretório some com ele.

Ordem de grandeza no laboratório a 510 TPS, conta de bolso: cerca de 650 bytes por CDR e 330
por linha de ledger, perto de 35 CDRs/s e 130 linhas de ledger/s por pod, ou seja, uns 6 GB
por dia por pod no store `memory` (2 GB no store `oracle`, em que o ledger vai para o banco).
O PVC padrão de 10Gi (`ocs.persistence.size`) enche em menos de 2 dias se a coleta parar.

## Impacto

| Dimensão | Store `oracle` | Store `memory` |
|---|---|---|
| Cliente | CCR-T e CCR-EVENT com 5012 enquanto não grava; o SMS (EVENT) falha | Igual, e também todo CCR-U com uso a debitar, porque o ledger está no mesmo volume |
| Saldo | O CCR-T debita e libera as reservas antes de gravar o CDR: saldo debitado, sessão encerrada, **CDR perdido** | O débito é aplicado em memória antes de o ledger falhar: saldo debitado **sem CDR e sem ledger** |
| Conciliação | As sessões aparecem no `ocs-ra` como `ledger_only` | Invisível para o `ocs-ra`; a fonte que sobra é o registro do PCEF/SMF |
| Severidade | SEV2 enquanto não há perda; SEV1 com perda confirmada | SEV1: há perda desde o primeiro minuto |

## Primeiros 5 minutos

- [ ] Quais pods? O alerta é por `instance`; a consulta 3 mostra pods que o alerta não vê.
- [ ] **Não reinicie o pod ainda.** Descubra se `/app/var` é PVC ou `emptyDir` (primeiro
      comando abaixo). Com `emptyDir`, reiniciar apaga os CDRs não coletados.
- [ ] Espaço e teste de escrita em `/app/var/cdr`.
- [ ] Arquivo da hora corrente existe e está crescendo? Algum descritor `(deleted)`?
- [ ] Logs ERROR do pod: a última linha de `exc` diz a causa.

## Diagnóstico

### PromQL

```promql
# 1. CDRs gravados e encerramentos contados, por pod (o que o alerta compara)
sum by (instance) (increase(ocs_cdr_records_total[15m]))
sum by (instance) (
  increase(ocs_diameter_requests_total{command="CCR", request_type=~"TERMINATION|EVENT", result_code="2001"}[15m])
)

# 2. CDRs por causa: parou só uma (ex.: só SESSION_TIMEOUT, que é gravado pela varredura)?
sum by (instance, cause) (rate(ocs_cdr_records_total[15m]))

# 3. 5012 por pod e tipo de CCR: TERMINATION e EVENT (e UPDATE no store memory) num pod só
#    é a escrita falhando por exceção (event=ccr.failed), que este alerta não vê
sum by (instance, request_type) (rate(ocs_diameter_requests_total{command="CCR", result_code="5012"}[15m]))

# 4. CCRs que falharam no período, para o registro de perda (troque 1h pela duração do incidente)
sum by (instance, request_type) (increase(ocs_diameter_requests_total{command="CCR", result_code="5012"}[1h]))

# 5. varredura: expirações pararam junto? (no store memory a varredura grava ledger e CDR)
sum by (instance) (rate(ocs_reservations_expired_total[15m]))
ocs_active_sessions
```

### Logs

```bash
# causa das exceções no pod afetado: mensagem e última linha do traceback
kubectl -n ocs logs ocs-1 --since=1h \
  | jq -rR 'fromjson? | select(.level=="ERROR") | "\(.msg) | \((.exc // "") | split("\n") | map(select(length > 0)) | last)"' \
  | sort | uniq -c | sort -rn | head
```

`ccr failed` (`event=ccr.failed`) com `OSError: [Errno 28] No space left on device` é volume cheio;
`[Errno 30] Read-only file system`, volume remontado só leitura; `[Errno 13] Permission
denied`, permissão, que costuma aparecer na virada da hora, quando o gravador abre o arquivo
novo. `housekeeping failed` com o mesmo erro é a varredura de reservas e sessões inativas
falhando pelo mesmo motivo.

Não existe evento de log por CDR gravado: a prova de gravação é `ocs_cdr_records_total`
(consulta 1) e o arquivo.

### Arquivos e volume

```bash
# PVC ou emptyDir? Vazio aqui significa emptyDir (persistence desabilitada no chart)
kubectl -n ocs get statefulset ocs -o jsonpath='{.spec.volumeClaimTemplates[*].metadata.name}{"\n"}'

# espaço, arquivos mais recentes, hora UTC do pod e teste de escrita
kubectl -n ocs exec ocs-1 -- df -h /app/var
kubectl -n ocs exec ocs-1 -- ls -lt --time-style=full-iso /app/var/cdr | head -5
kubectl -n ocs exec ocs-1 -- date -u +%Y%m%d%H
kubectl -n ocs exec ocs-1 -- sh -c 'touch /app/var/cdr/.probe && rm /app/var/cdr/.probe && echo gravavel'

# o processo (PID 1) ainda escreve num arquivo que saiu do diretório?
kubectl -n ocs exec ocs-1 -- sh -c 'ls -l /proc/1/fd | grep -E "/app/var/(cdr|ledger)"'

# PVC e eventos do volume (remontagem só leitura, falha de anexação, despejo)
kubectl -n ocs get pvc
kubectl -n ocs describe pvc data-ocs-1 | sed -n '/Events/,$p'
kubectl -n ocs get events --field-selector involvedObject.name=ocs-1 --sort-by=.lastTimestamp
```

O arquivo da hora corrente (`cdr-<nó>-<date -u +%Y%m%d%H>.jsonl`) deve ter mtime de segundos
atrás com tráfego. Uma linha `(deleted)` na saída de `/proc/1/fd` significa que alguém
apagou ou tirou do volume o arquivo aberto: tudo o que foi escrito nele desde então está só
nesse descritor e some na virada da hora. Copie antes (mitigação 1, segunda linha).

### Carga na tabela `cdr` do Oracle

O OCS deste repositório grava CDR só em arquivo. A tabela `cdr` do schema
(`db/oracle/schema/010_tables.sql`, partição diária por `created_at`) é o destino da carga feita
pela mediação. Se a carga parar, os arquivos continuam íntegros e este alerta não dispara; a
assinatura descrita em `db/oracle/README.md` (tudo normal até 00:00 UTC, nada depois, porque a
partição do dia não pôde ser criada) aparece na carga, não no OCS. Verificação:
`tablespace_usage.sql` no relatório do `ocs-oracle-doctor`.

```bash
ocs-oracle-doctor --dsn "$OCS_ORACLE_DSN" --user "$OCS_ORACLE_USER" --password-env OCS_ORACLE_PASSWORD --out doctor.md
```

### Causas e assinaturas

| Causa | Assinatura |
|---|---|
| Volume cheio | `df` em 100 %; `No space left on device`; consulta 3 subindo |
| `emptyDir` acima do `sizeLimit` (`ocs.persistence.emptyDirSizeLimit`, 1Gi) | O kubelet despeja o pod (`Evicted` nos eventos) e o diretório é apagado: perda |
| Volume remontado só leitura | Teste de escrita falha com `Read-only file system`; erro de I/O nos eventos do nó |
| Permissão | `Permission denied` na virada da hora; mudança recente em `podSecurityContext` (`fsGroup`) |
| Coletor apagando ou movendo o arquivo aberto | `(deleted)` em `/proc/1/fd`; arquivo da hora corrente ausente com o contador subindo |
| Regressão no gravador | Alerta disparando com `df` e escrita normais, logo depois de versão nova |

## Mitigação (do menor para o maior risco)

| # | Ação | Quando | Custo e risco |
|---|---|---|---|
| 1 | **Preservar** o que existe: `kubectl -n ocs cp ocs-1:/app/var/cdr ./ocs-1-cdr` (e `/app/var/ledger` no store `memory`). Arquivo aberto e apagado: `kubectl -n ocs exec ocs-1 -- cat /proc/1/fd/<N> > ocs-1-cdr-recuperado.jsonl`, com o `N` da listagem de `/proc/1/fd` | Sempre, antes de qualquer outra ação | Nenhum. Com `emptyDir` é a ação mais importante do incidente |
| 2 | Liberar espaço movendo para o arquivamento só arquivos de horas **fechadas** (hora no nome menor que `date -u +%Y%m%d%H`); nunca apagar, nunca mexer no arquivo da hora corrente | Volume cheio | Baixo |
| 3 | Expandir o PVC: `kubectl -n ocs patch pvc data-ocs-1 -p '{"spec":{"resources":{"requests":{"storage":"20Gi"}}}}'` | Volume cheio e StorageClass com expansão | Baixo; expansão online na maioria dos drivers CSI. O `volumeClaimTemplates` do StatefulSet é imutável: para os pods futuros, ajuste `ocs.persistence.size` e siga o procedimento com `--cascade=orphan` de `deploy/helm/ocs/README.md` |
| 4 | Corrigir o coletor da mediação para pegar só horas fechadas | Arquivo aberto sumindo | Nenhum no OCS |
| 5 | Reverter a versão | Regressão no gravador | Reinicia pods: perde as sessões em memória. Só depois da ação 1 |
| 6 | Reiniciar o pod | Volume só leitura que só volta com remontagem, ou gravador que não volta a escrever 2 min depois de liberado o espaço | Perde as sessões do pod e, com `emptyDir`, tudo o que não foi copiado na ação 1 |

Depois das ações 2 ou 3, confirme que o pod voltou a gravar (teste de escrita, mtime do
arquivo e consulta 1) antes de encerrar a mitigação.

### Recuperação dos registros

A reconstrução é procedimento de revenue assurance, não automático, e os registros
reconstruídos são marcados como tal antes de seguir para o faturamento.

- **Store `oracle`.** Cada sessão encerrada sem CDR tem débito na tabela `ledger`. Rode a
  conciliação do período (`README.md`, seção "Conciliação com `ocs-ra`"): essas sessões são o
  `ledger_only` com débito anterior ao fim do incidente. O código de saída continua 0, porque
  débito sem CDR também é sessão aberta; o número está em `ledger_only_count` e a amostra em
  `ledger_only`. A conciliação é monetária: consumo só de franquia não aparece e precisa ser
  levantado na tabela `ledger` por `session_id`.
- **Store `memory`.** O débito feito com o volume cheio não gerou nem CDR nem ledger. O que
  sobra é o registro do PCEF/SMF e a captura, se houver. Registre no incidente a janela UTC e
  o número de CCR-T e CCR-U que falharam (consulta 4 com a janela do incidente).

## Escalonamento

| Situação | Quem |
|---|---|
| Perda de CDR confirmada | IC (SEV1), revenue assurance e jurídico/regulatório conforme a política de guarda de registros |
| Volume, StorageClass, nó | Time de plataforma |
| Coletor da mediação | Time de mediação/faturamento |
| Tablespace da tabela `cdr` | DBA de plantão |
| Regressão no gravador | Time de charging |

## Verificação da recuperação

- [ ] `increase(ocs_cdr_records_total[15m])` voltou em todos os pods, na proporção habitual
      em relação a CCR-T e CCR-EVENT bem-sucedidos.
- [ ] 5012 do pod (consulta 3) de volta ao patamar dos outros pods.
- [ ] Nenhum `event=ccr.failed` novo; arquivo da hora corrente com mtime recente;
      nenhum `(deleted)` em `/proc/1/fd`.
- [ ] Espaço em `/app/var` com folga (abaixo de 70 %).
- [ ] Conciliação do período executada; lacuna registrada no incidente com o número de
      sessões, a janela UTC e a estimativa em R$.
