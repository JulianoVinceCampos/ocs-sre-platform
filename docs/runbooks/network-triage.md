# Runbook: triagem de rede para peers Diameter (L3/L4/L7)

Árvore de decisão para quando um peer Diameter não conecta, cai, oscila ou fica lento.
Serve para os três trechos: cliente (PCEF/PGW/SMF) → NLB → DRA, DRA → OCS e qualquer peer
externo. Não tem alerta próprio; os runbooks `diameter-peer-down.md`, `ocs-high-latency.md`
e `ocs-slo-burn.md` mandam para cá.

Regra de trabalho: **descer pelas camadas na ordem e provar cada uma antes de subir.**
Metade dos incidentes de "Diameter caiu" é DNS, filtro ou MTU, e se resolve sem ler uma
linha de código do OCS.

## 1. Escopo antes de tudo

| Pergunta | Como responder | O que indica |
|---|---|---|
| Um peer ou todos? | `dra_upstream_up` por `upstream`; `ocs_diameter_peers_connected` por pod | Um peer: o pod ou o caminho até ele. Todos: política, DNS, DRA |
| Um DRA ou todos? | `dra_upstream_up` por `instance` | Um DRA: nó, CNI, conntrack daquele nó |
| Clientes chegam ao DRA? | `dra_client_connections` | 0: o problema está antes do DRA (NLB, rede do core) |
| Desde quando? Mudou algo? | Eventos, histórico do chart, mudanças de rede | Correlação com mudança resolve a maioria dos casos |

Coleta inicial em um comando (DNS, rota, porta e handshake Diameter):

```bash
scripts/net-triage.sh ocs-dra.ocs.svc.cluster.local 3868 ocs.lab
```

## 2. `ocs-netprobe`: o código de saída escolhe o ramo

```bash
# do ponto de vista do DRA até um OCS
DRA=$(kubectl -n ocs get pods -l app.kubernetes.io/component=dra -o name | head -1)
kubectl -n ocs exec "$DRA" -- ocs-netprobe ocs-1.ocs-headless.ocs.svc.cluster.local:3868 --count 5 --timeout 3 --json
echo "saida=$?"

# do ponto de vista de um cliente até o DRA (de uma máquina na rede do core ou do laboratório)
ocs-netprobe ocs-dra.ocs.svc.cluster.local:3868 --count 5 --timeout 3 --json
```

| Saída | Significado | Camada | Próximo passo |
|---|---|---|---|
| 0 | DNS, TCP, CER/CEA e DWR/DWA funcionaram agora | Nenhuma falha permanente | Falha intermitente ou de aplicação: captura (seção 6), retransmissões (4.4) e **MTU (3.3)**: as mensagens do probe são pequenas e passam mesmo com PMTUD quebrado |
| 2 | Nome não resolve | DNS | Seção 3.1. Confira a mensagem: erro de sintaxe na linha de comando também pode sair com 2 |
| 3 | TCP recusado (RST) | L4: host alcançável, nada aceitando na porta | Seção 4.1 |
| 4 | TCP timeout (pacote descartado em silêncio) | L3/L4: filtro, rota, NLB, conntrack | Seções 3.2, 4.2, 4.3 |
| 5 | CER falhou (rejeitado ou sem CEA) | L7: capacidades, identidade | Seção 5.1 |
| 6 | DWR sem resposta | L7 sobre L4: peer congelado, janela zero, middlebox | Seção 5.2 e 4.4 |

```mermaid
flowchart TD
  P["ocs-netprobe HOST:3868 --json"] --> S{saída}
  S -->|2| DNS["3.1 DNS: A, SRV, NAPTR, headless vazio"]
  S -->|3| RST["4.1 RST: porta sem processo, Service sem endpoints"]
  S -->|4| TO["4.2 e 4.3 timeout: SG, NACL, NetworkPolicy, rota, NLB, conntrack"]
  S -->|5| CER["5.1 CER: 5010, 3010, identidade, realm"]
  S -->|6| DWR["5.2 DWR: peer congelado, janela zero, middlebox"]
  S -->|0| OK{"falha intermitente?"}
  OK --> MTU["3.3 MTU e PMTUD"]
  OK --> RET["4.4 retransmissões e janela zero"]
  OK --> CAP["6 captura: result codes e latência"]
```

## 3. L3: nomes, rotas e MTU

### 3.1 DNS (saída 2)

Dentro do cluster:

```bash
# o que o DRA enxerga: o Service headless só publica pods Ready
kubectl -n ocs exec "$DRA" -- python -c \
  "import socket; print(sorted({a[4][0] for a in socket.getaddrinfo('ocs-headless.ocs.svc.cluster.local', 3868, proto=socket.IPPROTO_TCP)}))"
kubectl -n ocs get endpointslices -l kubernetes.io/service-name=ocs-headless -o wide
kubectl -n kube-system logs -l k8s-app=kube-dns --since=10m --tail=-1 | tail -50
```

- **Resposta vazia não é DNS quebrado.** Sem pod Ready, o headless não tem registro. O
  problema é readiness (`ocs-slo-burn.md`, seção `OCSNotReady`), não CoreDNS.
- **NXDOMAIN para nome externo dentro do pod:** `ndots:5` faz nomes com menos de 5 pontos
  passarem antes pelos domínios de busca do cluster. Use FQDN com ponto final para peers
  externos.
- **Mudança de IP não percebida:** cache e TTL. PCEFs costumam ter o peer configurado por IP
  literal, sem DNS; nesse caso, mudança de IP do NLB exige mudança no PCEF.

Descoberta dinâmica de peers (RFC 6733, seção 5.2, e RFC 6408), quando o cliente usa:

```bash
dig +short NAPTR ocs.lab                 # S-NAPTR: serviço aaa+ap4:diameter.tcp (aplicação 4, DCCA)
                                         # legado RFC 3588: AAA+D2T (TCP), AAA+D2S (SCTP)
dig +short SRV _diameter._tcp.ocs.lab    # porta e alvo
dig +short A <alvo do SRV>
```

Falhas típicas: NAPTR anunciando só SCTP (`AAA+D2S`) para um peer que só fala TCP; SRV
apontando para nome sem registro A; zona servida só para uma das redes.

### 3.2 Rota (saída 4)

```bash
ip route get <IP do peer>
tracepath -n <IP do peer>       # rota e MTU do caminho
```

Rota assimétrica com firewall com estado no meio: o SYN passa por um caminho, o SYN-ACK
volta por outro e é descartado. No probe aparece como timeout. Na nuvem, confira tabelas de
rota da subnet, anexos de Transit Gateway e a rota anunciada pelo Direct Connect ou VPN até a
rede de sinalização do core.

### 3.3 MTU e fragmentação (saída 0 com falhas intermitentes)

Assinatura clássica: conexão sobe, CER e DWR funcionam (mensagens pequenas), mas parte dos
CCR/CCA expira. São os grandes: vários Multiple-Services-Credit-Control, AVPs de 5G. O
caminho até o core costuma passar por IPsec ou túnel com MTU menor que 1500, e se o ICMP
"fragmentation needed" está bloqueado, o PMTUD não funciona e o segmento grande some.

```bash
ping -M do -s 1472 -c 3 <IP do peer>   # 1500 bytes no fio; falhou, reduza até passar
ping -M do -s 1400 -c 3 <IP do peer>
tracepath -n <IP do peer>              # informa o pmtu de cada salto
```

Na captura: `tcp.analysis.retransmission && tcp.len > 1300` (só os segmentos grandes
retransmitem) e `icmp.type == 3 && icmp.code == 4` (se o ICMP chega a algum lado). Correção:
liberar ICMP tipo 3 código 4 nos security groups, NACLs e firewalls, ou ajustar MSS (clamp)
no túnel. Sobrecargas comuns: VXLAN/Geneve cerca de 50 bytes, IPsec de 50 a 73 bytes.

## 4. L4: portas, filtros e transporte

### 4.1 Conexão recusada (saída 3)

O host respondeu com RST: nada aceita na porta.

```bash
kubectl -n ocs get pods -l app.kubernetes.io/component=ocs -o wide    # pod existe, está Running?
kubectl -n ocs get endpointslices -l kubernetes.io/service-name=ocs-headless -o wide
kubectl -n ocs logs ocs-1 --previous | tail -20                         # reiniciou?
```

Causas: pod reiniciando (a porta abre segundos depois da inicialização), processo escutando
em outro endereço ou porta (`OCS_DIAMETER_LISTEN`, `DRA_LISTEN`), Service sem endpoints (o
kube-proxy rejeita a conexão, e o cliente vê o mesmo que um RST).

### 4.2 Timeout: filtros (saída 4)

Descarte silencioso quase sempre é política.

| Filtro | Onde olhar | Pegadinha |
|---|---|---|
| NetworkPolicy | `kubectl -n ocs get networkpolicy -o yaml` | O chart só admite a 3868 do OCS a partir dos pods do DRA, e a do DRA a partir de `dra.clientCidrs` e dos CIDRs de health check. Gerador de carga ou probe em outro namespace precisa estar em `dra.networkPolicy.extraClientPeers`. Com `store=oracle`, sem `ocs.oracle.egressCidrs` o OCS não chega ao banco e nunca fica Ready |
| Security group | Grupo dos alvos do NLB e dos nós | Com `preserve_client_ip`, o alvo vê o IP do **cliente**: o grupo precisa liberar os CIDRs do core, não o do NLB. Health check vem dos ENIs do NLB (CIDR da VPC) na 9300 |
| NACL | Subnets do NLB e dos nós | NACL não tem estado: sem liberar o retorno para portas efêmeras (1024 a 65535), o SYN chega e o SYN-ACK morre |
| Firewall do core | Lado do cliente | Regras por IP de origem: um DRA novo com IP novo fica de fora |

Teste de bisseção: rode o `ocs-netprobe` de um pod no mesmo namespace e de outro namespace;
do nó; de fora do cluster. A primeira origem que falha delimita o filtro.

### 4.3 NLB e conntrack (saída 4 ou quedas periódicas)

**NLB** (entrada dos clientes no DRA):

- Health check HTTP em `/readyz`, porta 9300. DRA NotReady sai do alvo. Se todos os alvos
  ficarem não saudáveis, o NLB passa a mandar para todos (fail open): não confie no health
  check como proteção.
- Cross-zone: o chart liga por padrão. Com cross-zone desligado e o PCEF fixado num IP zonal
  (o normal em Diameter, configurado por IP literal), todo o tráfego daquele cliente vai para
  os DRAs de uma zona só; zona sem DRA saudável significa timeout para aquele cliente.
- Deregistration delay de 30 s com encerramento de conexões: num rollout do DRA, o NLB corta as
  conexões remanescentes depois de 30 s e os PCEFs reconectam.
- Timeout de ociosidade do NLB para TCP: 350 s. O Tw do lado do cliente precisa ser menor, ou
  a conexão ociosa some sem aviso e o próximo pacote recebe RST. Assinatura: quedas a cada
  6 min em horário sem tráfego.

```bash
aws elbv2 describe-target-health --target-group-arn <ARN do target group do DRA>
```

**Conntrack** (tabela de conexões do nó cheia): conexões já estabelecidas seguem, conexões
novas falham de forma intermitente. Diameter usa poucas conexões longas; quem enche a tabela
é outro tráfego do nó (DNS em UDP, health checks, scraping).

```bash
kubectl debug node/<nó> -it --image=<imagem de debug aprovada> -- chroot /host sh -c \
  'cat /proc/sys/net/netfilter/nf_conntrack_count /proc/sys/net/netfilter/nf_conntrack_max; \
   dmesg | grep -i conntrack | tail -5; conntrack -S | head'
```

`nf_conntrack: table full, dropping packet` no dmesg, ou `insert_failed` e `drop` crescendo no
`conntrack -S`, fecham o diagnóstico. Correção: aumentar `nf_conntrack_max` e achar quem
consome a tabela.

### 4.4 Retransmissões e janela zero (saída 0 ou 6, latência alta)

```bash
kubectl debug -it ocs-1 -n ocs --image=<imagem de debug aprovada> --target=ocs -- \
  sh -c "ss -tni '( sport = :3868 or dport = :3868 )'; nstat -az TcpRetransSegs TcpExtTCPTimeouts"
```

| Observação no `ss` | Significado |
|---|---|
| `retrans` crescendo, `rto` alto | Perda no caminho (ou MTU, seção 3.3) |
| `Recv-Q` crescendo no OCS | A aplicação não está lendo o socket: processo congelado ou CPU estrangulada. O OCS anuncia janela zero, o peer para de enviar, o DWR fica na fila e o watchdog derruba a conexão |
| `Send-Q` crescendo no OCS | O peer não está lendo, ou o caminho está perdendo pacotes |

Na captura: `tcp.analysis.retransmission`, `tcp.analysis.zero_window`,
`tcp.analysis.window_full`, `tcp.analysis.duplicate_ack`, `tcp.flags.reset == 1`.

## 5. L7: Diameter

### 5.1 CER rejeitado (saída 5)

| Result-Code no CEA | Causa | Correção |
|---|---|---|
| 5010 DIAMETER_NO_COMMON_APPLICATION | O CER não anuncia `Auth-Application-Id` 4 (DCCA), ou só anuncia Accounting ou Relay | Configuração de aplicações do cliente |
| 3010 DIAMETER_UNKNOWN_PEER | O Origin-Host do cliente não está na lista de peers aceitos | Cadastrar o peer, ou corrigir o Origin-Host do cliente |
| Sem CEA, conexão fechada | Eleição (RFC 6733, seção 5.6.4) quando os dois lados conectam ao mesmo tempo; ou identidade duplicada | Ver abaixo |

Identidade duplicada: duas instâncias com o mesmo Origin-Host disputam a mesma entrada na
tabela de peers e uma das conexões é derrubada; o upstream fica alternando entre conectado e
desconectado. Por isso o OCS roda como StatefulSet (Origin-Host `ocs-N.ocs.lab` derivado do
nome do pod) e cada réplica do DRA tem identidade própria derivada do nome do pod. Nunca fixe
`OCS_ORIGIN_HOST` ou `DRA_ORIGIN_HOST` num valor único para várias réplicas.

Realm errado não aparece no CER: aparece depois, como 3003 (REALM_NOT_SERVED) nos CCRs.

Filtros: `diameter.cmd.code == 257 && diameter.flags.request == 0 && diameter.Result-Code != 2001`;
inspecione `diameter.Origin-Host`, `diameter.Origin-Realm`, `diameter.Auth-Application-Id` e
`diameter.Host-IP-Address` no CER.

### 5.2 Watchdog (saída 6, quedas com motivo "watchdog")

Device-Watchdog (RFC 3539): depois de Tw sem receber nada, o peer manda DWR; sem DWA em Tw, a
conexão é dada como morta e o tráfego vai para outro peer. Tw é `OCS_WATCHDOG_INTERVAL=30`
no OCS e `DRA_WATCHDOG_INTERVAL=6` no DRA, com variação aleatória; um peer mudo é detectado
em 2 a 3 × Tw.

| Assinatura | Causa provável |
|---|---|
| DWR sai, DWA nunca chega, e nenhum outro pacote do peer | Partição de rede ou peer morto sem FIN (nó congelado) |
| DWA chega atrasado, depois de vários CCAs atrasados | Processo do peer congelado: estrangulamento de CPU, bloqueio do laço de eventos (`ocs-high-latency.md`) |
| Janela zero antes do DWR | O peer não está lendo o socket (4.4) |
| Quedas regulares em período ocioso | Middlebox com timeout de ociosidade menor que Tw (4.3) |

Filtros: `diameter.cmd.code == 280`, `diameter.cmd.code == 280 && diameter.answer_time > 1`,
`diameter.cmd.code == 282` (DPR, encerramento gracioso: esperado em rollout).

## 6. Captura e filtros

```bash
# captura padronizada (porta, interface, duração, diretório)
scripts/diameter-capture.sh -i any -p 3868 -d 60 -o /tmp/cap
ocs-pcap "$(ls -t /tmp/cap/*.pcap* | head -1)" --top 5 --slow-ms 50
ocs-pcap "$(ls -t /tmp/cap/*.pcap* | head -1)" --json > pcap-resumo.json

# no laboratório, captura do lado do cliente simulado
ocs-loadgen --target 127.0.0.1:3868 --sessions 200 --concurrency 20 --pcap /tmp/cliente.pcap
```

tcpdump (BPF) quando não há o script:

```bash
tcpdump -i any -nn -s 0 -w /tmp/diameter.pcap 'tcp port 3868'
tcpdump -i any -nn 'tcp port 3868 and (tcp[tcpflags] & (tcp-syn|tcp-rst) != 0)'   # só SYN e RST
tcpdump -i any -nn 'icmp[icmptype] == icmp-unreach and icmp[icmpcode] == 4'       # fragmentation needed
```

Filtros de exibição do Wireshark:

| Filtro | Para quê |
|---|---|
| `tcp.port == 3868` | Todo o tráfego Diameter (decodificado como Diameter por padrão nessa porta) |
| `diameter.cmd.code == 272` | Credit-Control (CCR/CCA) |
| `diameter.cmd.code == 257` | Capabilities-Exchange (CER/CEA) |
| `diameter.cmd.code == 280` | Device-Watchdog (DWR/DWA) |
| `diameter.cmd.code == 282` | Disconnect-Peer (DPR/DPA) |
| `diameter.flags.request == 0 && diameter.Result-Code != 2001` | Respostas de erro (inclui 4010/4012, que são esperadas) |
| `diameter.Result-Code == 3002` | Não entregue (gerado pelo DRA) |
| `diameter.flags.T == 1` | Retransmissões com flag T (failover do DRA ou do cliente) |
| `diameter.CC-Request-Type == 2` | Só CCR-U (1 = I, 3 = T, 4 = EVENT) |
| `diameter.Destination-Host == "ocs-1.ocs.lab"` | Tráfego preso a um OCS |
| `diameter.Session-Id == "<id>"` | Uma sessão inteira |
| `diameter.answer_time > 0.05` | Respostas acima do SLI de latência |
| `tcp.analysis.retransmission` | Retransmissões TCP |
| `tcp.analysis.zero_window` | Receptor sem buffer |
| `icmp.type == 3 && icmp.code == 4` | PMTUD |

## 7. Sintoma → camada

| Sintoma | Primeiro suspeito |
|---|---|
| Nunca conecta, timeout | Filtro (4.2), rota (3.2), NLB sem alvo na zona (4.3) |
| Nunca conecta, recusado | Pod fora ou porta errada (4.1) |
| Conecta e cai logo após o CER | CER rejeitado ou identidade duplicada (5.1) |
| Conecta, CER e DWR OK, alguns CCRs expiram | MTU (3.3) |
| Cai a cada poucos minutos em horário ocioso | Timeout de ociosidade de middlebox maior que o Tw do cliente (4.3) |
| Cai sob carga, motivo watchdog | Processo congelado ou janela zero (4.4, 5.2) |
| Conexões novas falham às vezes, existentes seguem | Conntrack (4.3) |
| Só um DRA perde um upstream | Nó ou CNI daquele DRA |
| Tudo OK na rede, CCRs com erro | Não é rede: `ocs-slo-burn.md` |

## 8. Escalonamento

| Ramo | Quem |
|---|---|
| Security group, NACL, NLB, rota, Direct Connect, VPN | Time de rede e de nuvem, com a saída do `ocs-netprobe --json` e a captura |
| NetworkPolicy, CNI, conntrack, CoreDNS | Time de plataforma |
| CER, identidade, aplicações do cliente | Time de core de pacotes (lado cliente) ou time de charging (lado OCS/DRA) |
| Componente de fornecedor | `docs/sre/vendor-governance.md`, seção 7 |

## 9. Verificação

- [ ] `ocs-netprobe` sai 0 a partir de todas as origens que falhavam.
- [ ] `dra_upstream_up` estável (sem alternância) por 30 min.
- [ ] Captura de 60 s sem `tcp.analysis.retransmission` relevante e sem 3002.
- [ ] Causa e correção registradas no incidente, com a evidência (saída do probe, captura).
