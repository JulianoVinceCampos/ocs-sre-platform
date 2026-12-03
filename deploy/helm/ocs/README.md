# Chart Helm `ocs`

Implanta o OCS (`ocs-server`, Gy/Ro Diameter + Nchf 5G) e o DRA (`ocs-dra`) de referência
deste repositório. É uma implementação de laboratório: as decisões abaixo são as que eu
tomaria em produção, mas nada aqui roda em operadora.

Contratos (portas, variáveis, métricas, alertas) em
[`docs/architecture/interfaces.md`](../../../docs/architecture/interfaces.md).

```
 núcleo da operadora                         cluster (namespace ocs)
 ┌───────────────┐  DX/TGW   ┌────────────┐  ┌──────────────────────┐   1 conexão Diameter
 │ PGW/PCEF, SMF ├──────────►│ NLB interno├─►│ DRA (Deployment, HPA)├──┬──────────────► ocs-0
 └───────────────┘ TCP 3868  │ ip targets │  └──────────────────────┘  ├──────────────► ocs-1
                  clientCidrs└────────────┘   descobre via DNS do       └──────────────► ocs-2
                                              Service headless            (StatefulSet)
 SMF (in-cluster) ── HTTP 8080 ──► Service <release>-nchf (ClusterIP) ──► pods OCS
 Prometheus (ns monitoring) ── 9300 ──► /metrics /healthz /readyz (OCS e DRA)
```

## Decisões de projeto

### OCS como StatefulSet

- **Identidade Diameter estável.** `OCS_ORIGIN_HOST` não é definido no manifesto: o
  processo deriva `<hostname>.<realm>` e, num StatefulSet, o hostname é o nome do pod
  (`ocs-0` → `ocs-0.ocs.lab`). Depois de um restart o peer volta com o mesmo Origin-Host.
- **Roteamento estável.** O DRA roteia por `Destination-Host` quando presente (CCR-U/T, que
  o PGW endereça ao servidor que respondeu o CCR-I) e por rendezvous hashing do
  `Session-Id` nos demais casos (CCR-I, CCR-EVENT de SMS). Com nomes estáveis o hash não
  muda quando um pod reinicia; só muda quando o conjunto de pods muda, e mesmo assim o
  rendezvous remapeia apenas a fração do pod que entrou ou saiu.
- **Volume próprio por pod.** `volumeClaimTemplates` montado em `/app/var` (CDRs em
  `var/cdr`, ledger em `var/ledger`). A `persistentVolumeClaimRetentionPolicy` é `Retain`
  nos dois casos: CDR é registro de faturamento e precisa sobreviver a scale-in e a
  `helm uninstall` para a conciliação (`ocs-ra`).
- **`podManagementPolicy: Parallel`.** Os pods não dependem uns dos outros; após uma queda
  total todos os peers voltam ao mesmo tempo.
- **`minReadySeconds` ≥ `dra.discoveryInterval`** (validado na renderização): o rollout só
  substitui o próximo pod depois que todos os DRAs já descobriram e conectaram o anterior.
- **Canário por partição.** `ocs.updateStrategy.rollingUpdate.partition=2` atualiza só o
  `ocs-2`; compare os SLIs desse pod e depois baixe para `0`.

### Service headless + DRA (e por que não ClusterIP)

Diameter é um protocolo de **conexões longas entre peers identificados**, com watchdog
(DWR/DWA, RFC 3539) por conexão. Um Service ClusterIP balanceia por conexão TCP no
kube-proxy, não por mensagem: o DRA teria uma conexão presa a um pod arbitrário, não
conseguiria endereçar um `Origin-Host` específico (quebrando o roteamento por
`Destination-Host` das sessões abertas) e não conseguiria detectar a falha de um OCS
individual.

Por isso o OCS é exposto por um Service **headless** (`<release>-headless`, `clusterIP:
None`, `publishNotReadyAddresses: false`). O DRA resolve esse nome a cada
`DRA_DISCOVERY_INTERVAL` segundos, recebe um registro A por pod **Ready** e mantém uma
conexão Diameter com cada um. Pod que deixa de estar Ready sai do anel do DRA na descoberta
seguinte.

O Nchf (HTTP/JSON) usa um ClusterIP comum para o *create*. O recurso ChargingData fica no
pod que o criou, então *update*/*release* precisam chegar à mesma instância (endereço do pod
via `<pod>.<release>-headless.<ns>.svc`); a NetworkPolicy libera o SMF direto nos pods por
esse motivo.

### Drenagem graciosa

| t (s) | Evento |
|---|---|
| 0 | Pod marcado para remoção. EndpointSlice o marca *not ready*, o DNS headless para de retorná-lo; o DRA deixa de escolhê-lo para sessões novas na próxima descoberta. `preStop` dorme 5 s e o pod continua atendendo CCR-U/T das suas sessões |
| 5 | SIGTERM. `/readyz` passa a 503, o OCS envia DPR aos DRAs e drena as transações em andamento por `OCS_DRAIN_SECONDS` (10) |
| ~15 | Processo sai. `terminationGracePeriodSeconds: 30` deixa folga; a renderização falha se `preStop + drain + 5 s` não couber no grace period |

O que a drenagem **não** resolve: a sessão Gy vive na memória do pod que a abriu. Depois da
saída do pod, o próximo CCR-U com `Destination-Host` dele recebe `3002
DIAMETER_UNABLE_TO_DELIVER` do DRA e o PGW/SMF aplica o Credit-Control-Failure-Handling
configurado. A reserva órfã volta ao saldo pelo vencimento do Validity-Time (no modo
`oracle`, pelo job `abmf_pkg.expire_reservations`). Continuidade de sessão entre pods exigiria
estado de sessão externo, que este projeto não implementa.

### Pod endurecido

- `runAsNonRoot`, UID/GID `10001`, `fsGroup: 10001` (com `fsGroupChangePolicy:
  OnRootMismatch`), `seccompProfile: RuntimeDefault`: compatível com o perfil *restricted*
  do Pod Security Admission (`pod-security.kubernetes.io/enforce=restricted` no namespace).
- Contêiner com `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `capabilities:
  drop: [ALL]`; os únicos caminhos graváveis são `/app/var` (PVC) e `/tmp` (emptyDir com
  limite).
- `automountServiceAccountToken: false`: nenhum componente fala com a API do Kubernetes. O
  IRSA continua funcionando porque o webhook de identidade do EKS injeta o próprio volume
  de token projetado.
- `enableServiceLinks: false`: evita que cada Service do namespace vire variável de ambiente
  (um Service `ocs-*` injetaria `OCS_*_PORT` no mesmo prefixo das variáveis do OCS).
- ServiceAccounts separadas para OCS (recebe a role IRSA de escrita no S3) e DRA (exposto à
  rede do núcleo, sem permissão de nuvem).
- Memória com `request == limit` e **sem limite de CPU**: OOM kill é o pior modo de falha de
  um processo que guarda saldo em RAM, e o throttling do CFS aparece direto no p99 do CCR.

### Autoscaling

- **DRA:** HPA por CPU (2 a 6 réplicas) habilitado por padrão. É stateless; o scale-in é
  lento (1 pod a cada 5 min após 10 min de estabilização) porque derruba as conexões dos
  clientes daquele pod.
- **OCS:** HPA **só com `ocs.store=oracle`**. Com `store=memory` cada pod tem a sua cópia de
  saldos e reservas em RAM e não existe resharding: scale-in descartaria o estado do pod
  removido e scale-out subiria um pod com saldos recém-semeados. A renderização falha com
  mensagem explícita se `ocs.autoscaling.enabled=true` e `store=memory`. Com `oracle`, saldo
  e reserva são externos; as sessões abertas continuam presas ao pod via `Destination-Host` e
  só as sessões novas se redistribuem.
- **PDB:** OCS `minAvailable: 2`, DRA `maxUnavailable: 1`, ambos com
  `unhealthyPodEvictionPolicy: AlwaysAllow` (pod já quebrado não trava `kubectl drain`). A
  renderização falha se `minAvailable` for maior ou igual ao número de réplicas.

### Rede

- **NLB interno** via AWS Load Balancer Controller (`loadBalancerClass:
  service.k8s.aws/nlb`), alvos `ip`, cross-zone, `allocateLoadBalancerNodePorts: false`.
  `preserve_client_ip` ligado para o pod ver o IP real do PGW/SMF (o padrão do NLB com alvo
  `ip` é desligado), o que permite o `ipBlock` da NetworkPolicy e logs com o peer correto.
- **Health check HTTP em `/readyz` na porta 9300** em vez de TCP em 3868: um connect sem CER
  a cada 10 s vira ruído nos logs Diameter. Os health checks saem das ENIs do NLB, por isso
  `dra.service.healthCheckCidrs` (CIDR da VPC) é liberado na porta 9300.
- `deregistration_delay` de 30 s com `connection_termination`: alvo removido tem as conexões
  encerradas pelo NLB e os clientes reconectam num DRA vivo.
- `externalTrafficPolicy` não está no caminho com alvos `ip`; com alvos `instance` use
  `Local` (a renderização recusa `instance` + `Cluster` com `preserveClientIp`, que faria SNAT
  do cliente no nó).
- **NetworkPolicy (deny por padrão):**

  | Destino | Porta | Origem |
  |---|---|---|
  | OCS | 3868 | apenas pods do DRA da release |
  | OCS | 8080 | namespaces com `nf-type=smf` (`networkPolicy.nchfClients`) |
  | OCS, DRA | 9300 | namespace `monitoring`; no DRA também `healthCheckCidrs` |
  | DRA | 3868 | `dra.clientCidrs` (ipBlock), pod do `helm test`, `extraClientPeers` |
  | Egress OCS | 53, Oracle | CoreDNS; `ocs.oracle.egressCidrs:port` no modo oracle |
  | Egress DRA | 53, 3868 | CoreDNS; pods do OCS |

  No EKS a VPC CNI aplica NetworkPolicy quando o addon roda com `enableNetworkPolicy=true`
  (configurado em `deploy/terraform/modules/eks`).

### Observabilidade

- `metrics.podMonitor`: PodMonitor para OCS e DRA na porta `admin` (o DRA não tem Service
  expondo 9300). `jobLabel: app.kubernetes.io/component` produz `job="ocs"` e `job="dra"`.
- `metrics.prometheusRule`: embute `files/prometheus-rules.yaml` (fonte única das regras de
  SLO e alertas, a mesma usada pelo compose). O arquivo passa por `fromYaml` na renderização,
  então YAML inválido falha no `helm template`, não no Prometheus.
- `metrics.grafanaDashboards`: um ConfigMap por `files/dashboards/*.json`, com label
  `grafana_dashboard: "1"` para o sidecar do Grafana.

## Instalação

Pré-requisitos: Kubernetes ≥ 1.27, StorageClass com `volumeBindingMode:
WaitForFirstConsumer` (EBS é zonal: o volume precisa nascer na zona escolhida pelo
`topologySpreadConstraints`), Prometheus Operator para os recursos de monitoração e, na AWS,
AWS Load Balancer Controller ≥ 2.6.

```bash
kubectl create namespace ocs
kubectl label namespace ocs pod-security.kubernetes.io/enforce=restricted
```

### Modo `memory` (laboratório, kind/minikube)

```bash
helm upgrade --install ocs deploy/helm/ocs -n ocs \
  --set dra.service.type=ClusterIP \
  --set dra.service.aws.enabled=false \
  --set ocs.persistence.enabled=false
helm test ocs -n ocs --logs
```

### Modo `oracle` (EKS)

As credenciais nunca entram em values; o chart só referencia um Secret existente (crie-o
via External Secrets/Secrets Manager em vez de `kubectl create secret` em produção):

```bash
kubectl -n ocs create secret generic ocs-oracle \
  --from-literal=username=OCS_APP --from-literal=password="$(cat /run/secrets/ocs_app_pw)"

cd deploy/terraform/envs/prod
ROLE_ARN=$(terraform output -raw cdr_writer_role_arn)
VPC_CIDR=$(terraform output -raw vpc_cidr_block)
cd -

cat > /tmp/ocs-prod.yaml <<EOF
image:
  digest: sha256:<digest publicado pelo CI>
ocs:
  store: oracle
  oracle:
    dsn: ocs-db.example.internal:1521/OCSPDB
    existingSecret: ocs-oracle
    egressCidrs: ["10.60.10.0/24"]   # sub-rede do listener (RDS em outra VPC ou Exadata via DX)
  autoscaling:
    enabled: true
  nodeSelector: {workload: charging}
  tolerations:
    - {key: workload, operator: Equal, value: charging, effect: NoSchedule}
  serviceAccount:
    annotations:
      eks.amazonaws.com/role-arn: ${ROLE_ARN}
dra:
  clientCidrs: ["10.100.0.0/16"]
  service:
    healthCheckCidrs: ["${VPC_CIDR}"]
metrics:
  podMonitor: {enabled: true, labels: {release: kube-prometheus-stack}}
  prometheusRule: {enabled: true, labels: {release: kube-prometheus-stack}}
  grafanaDashboards: {enabled: true, namespace: monitoring}
EOF

helm upgrade --install ocs deploy/helm/ocs -n ocs -f /tmp/ocs-prod.yaml --atomic --timeout 10m
helm test ocs -n ocs --logs
scripts/k8s-triage.sh ocs
```

`terraform output helm_values` imprime o trecho de values derivado da infraestrutura (role
IRSA, CIDR da VPC, CIDRs dos clientes Diameter).

## Validação local

```bash
make helm-lint                     # helm lint + values.schema.json
helm template ocs deploy/helm/ocs -n ocs --set ocs.store=oracle   # falha: dsn, secret e egressCidrs ausentes
helm template ocs deploy/helm/ocs -n ocs --set ocs.autoscaling.enabled=true  # falha: store=memory
```

## Operação

- **Aumentar o volume:** `volumeClaimTemplates` é imutável. Expanda cada PVC
  (`kubectl patch pvc data-ocs-N ...`, StorageClass com `allowVolumeExpansion`), rode
  `kubectl delete statefulset ocs --cascade=orphan` (os pods continuam rodando) e faça o
  `helm upgrade` com o novo `ocs.persistence.size`.
- **Trocar `fullnameOverride`** renomeia todos os Origin-Host: trate como migração de peers,
  não como mudança cosmética.
- **Triagem:** `scripts/k8s-triage.sh <namespace>` (somente leitura) mostra pods não Ready,
  eventos, endpoints do headless × réplicas, PDB/HPA e a visão de upstreams de cada DRA.
- **Caos:** experimentos e game day em [`deploy/chaos/`](../../chaos/README.md).

## Values principais

| Chave | Padrão | Descrição |
|---|---|---|
| `image.repository` / `image.tag` / `image.digest` | `ghcr.io/julianovincecampos/ocs-sre-platform` / appVersion / `""` | Digest tem precedência sobre a tag |
| `realm` | `ocs.lab` | Origin-Realm de OCS e DRA |
| `ocs.replicaCount` | `3` | Pods OCS (cada um é um peer Diameter) |
| `ocs.store` | `memory` | `memory` ou `oracle` |
| `ocs.oracle.dsn` / `existingSecret` | `""` | Obrigatórios com `store=oracle` |
| `ocs.oracle.egressCidrs` / `port` | `[]` / `1521` | Egress para o banco (obrigatório com NetworkPolicy) |
| `ocs.seedSubscribers` | `1000` | Assinantes sintéticos (`memory`) |
| `ocs.validityTime` | `600` | Validity-Time padrão (s) |
| `ocs.drainSeconds` | `10` | Drenagem no SIGTERM |
| `ocs.tariffsOverride` | `""` | TOML montado em `/etc/ocs/tariffs.toml` |
| `ocs.persistence.enabled` / `size` | `true` / `10Gi` | PVC por pod em `/app/var` |
| `ocs.updateStrategy.rollingUpdate.partition` | `0` | Canário por ordinal |
| `ocs.pdb.minAvailable` | `2` | Menor que o número de réplicas |
| `ocs.autoscaling.enabled` | `false` | Só com `store=oracle` |
| `ocs.serviceAccount.annotations` | `{}` | Role IRSA de arquivamento de CDR |
| `ocs.nodeSelector` / `tolerations` | `{}` / `[]` | Node group `charging` do Terraform |
| `dra.clientCidrs` | `[]` | CIDRs dos PGW/SMF (NLB e NetworkPolicy); vazio = nenhum cliente externo |
| `dra.service.type` | `LoadBalancer` | `ClusterIP` em laboratório local |
| `dra.service.healthCheckCidrs` | `["10.40.0.0/16"]` | CIDR da VPC (health check do NLB) |
| `dra.service.aws.*` | NLB interno, `ip`, cross-zone | Anotações do AWS Load Balancer Controller |
| `dra.autoscaling.*` | `true`, 2–6, CPU 70 % | HPA do DRA |
| `dra.discoveryInterval` / `requestTimeout` / `watchdogInterval` | `10` / `2.0` / `6` | Descoberta, timeout e Tw do DRA |
| `networkPolicy.enabled` | `true` | Políticas de OCS e DRA |
| `networkPolicy.nchfClients.namespaceSelector` | `nf-type: smf` | Quem pode chamar o Nchf |
| `networkPolicy.monitoring.namespaceSelector` | `monitoring` | Quem pode raspar 9300 |
| `metrics.podMonitor.enabled` | `false` | PodMonitor de OCS e DRA |
| `metrics.prometheusRule.enabled` | `false` | Regras de `files/prometheus-rules.yaml` |
| `metrics.grafanaDashboards.enabled` | `false` | ConfigMaps de `files/dashboards/*.json` |
| `tests.netprobe.count` | `3` | DWRs do `helm test` |
