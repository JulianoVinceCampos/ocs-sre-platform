# Infraestrutura AWS (Terraform)

Infraestrutura de referência para rodar o chart [`deploy/helm/ocs`](../helm/ocs/README.md) em
EKS: rede, cluster e arquivo de CDR. É um laboratório; os valores de exemplo (contas, CIDRs,
IDs) são fictícios.

```
deploy/terraform/
├── .tflint.hcl
├── modules/
│   ├── network/       VPC 3 AZs, NAT, Flow Logs, endpoint S3, anexo opcional ao TGW
│   ├── eks/           EKS v20, add-ons, node groups system/charging, regras Diameter
│   └── cdr-archive/   S3 + KMS + Object Lock + role IRSA de escrita do OCS
└── envs/
    ├── dev/           NAT único, Spot no charging, retenção curta, API pública restrita
    └── prod/          NAT por AZ, On-Demand, Object Lock, API só privada
```

Módulos da comunidade usados (versões fixadas por restrição pessimista):
`terraform-aws-modules/vpc/aws ~> 5.16`, `terraform-aws-modules/eks/aws ~> 20.31`,
`terraform-aws-modules/iam/aws//modules/iam-role-for-service-accounts-eks ~> 5.48`.
Provider `hashicorp/aws ~> 5.95`, Terraform `>= 1.6`.

## Arquitetura

```
 Núcleo da operadora (PGW/PCEF, SMF)
        │ Direct Connect
        ▼
 Transit Gateway ── anexo na VPC (sub-redes privadas) ──────────────────────────────┐
                                                                                    │
 VPC 10.40.0.0/16 (prod)                                                            │
 ┌──────────────────────────────────────────────────────────────────────────────────▼───┐
 │ privadas /20 × 3 AZs                                                                 │
 │   NLB interno :3868 ──(alvo ip, IP do cliente preservado)──► pods DRA ──► pods OCS   │
 │   nós EKS: node group "system" (add-ons) e "charging" (OCS + DRA, taint)             │
 │   endpoint S3 (gateway) ──► bucket de arquivo de CDR (SSE-KMS, Object Lock)          │
 │ intra /24 × 3     ENIs do control plane do EKS (sem rota para internet)              │
 │ públicas /24 × 3  NAT gateways (1 por AZ em prod, 1 único em dev)                    │
 └──────────────────────────────────────────────────────────────────────────────────────┘
   Flow Logs (formato v5 com tcp-flags e pkt-srcaddr) ──► CloudWatch Logs
```

## Como o tráfego Diameter entra

1. **Direct Connect / Transit Gateway.** O PGW/PCEF (4G) e o SMF (5G) ficam na rede do núcleo
   da operadora. A sinalização chega pelo DX até o TGW; `modules/network` cria o anexo da VPC
   ao TGW nas sub-redes privadas e as rotas de volta para `diameter_client_cidrs`. As tabelas
   de rota do TGW (associação/propagação) pertencem à conta de rede dona do TGW.
2. **NLB interno.** O Service `LoadBalancer` do DRA (AWS Load Balancer Controller) cria um NLB
   `internal` nas sub-redes com a tag `kubernetes.io/role/internal-elb=1`. O security group do
   NLB só aceita `dra.clientCidrs` (`loadBalancerSourceRanges`).
3. **Alvo `ip` com IP do cliente preservado.** O NLB entrega direto no IP do pod DRA, com o
   endereço original do PGW/SMF. Por isso:
   - o security group dos nós (que os pods compartilham na VPC CNI) libera TCP 3868 de
     `diameter_client_cidrs` e TCP 9300 do CIDR da VPC (health check HTTP `/readyz` do NLB);
   - a NetworkPolicy do DRA consegue filtrar por `ipBlock` o cliente real;
   - as sub-redes privadas precisam de rota de volta ao cliente via TGW (criada aqui).
4. **DRA → OCS.** Dentro do cluster, o DRA abre uma conexão Diameter por pod OCS (Service
   headless). Detalhes no README do chart.

Defesa em camadas no 3868: SG do NLB → SG dos nós → NetworkPolicy do DRA → NetworkPolicy do OCS
(3868 só a partir do DRA).

## Escolhas de segurança

- **API do EKS:** acesso privado sempre ligado; em prod o endpoint público fica desligado, em
  dev é aberto só para `endpoint_public_access_cidrs` (validação recusa `0.0.0.0/0`).
- **Autenticação:** `authentication_mode = "API"` (access entries, sem ConfigMap `aws-auth`);
  administradores por `admin_role_arns` com `AmazonEKSClusterAdminPolicy`.
- **Secrets do Kubernetes** (credenciais Oracle) com envelope encryption numa CMK com rotação.
- **Logs do control plane** `api`, `audit`, `authenticator` no CloudWatch (365 dias em prod).
- **Nós:** AL2023, IMDSv2 obrigatório com hop limit 1 (pods não alcançam a role do nó; usam
  IRSA/Pod Identity), disco gp3 criptografado, acesso via SSM Session Manager (sem SSH),
  `aws_ebs_encryption_by_default` na conta/região.
- **NetworkPolicy aplicada pela própria VPC CNI** (`enableNetworkPolicy=true`), sem CNI extra.
- **Security group default da VPC sem regras.**
- **Arquivo de CDR:** bucket privado (`BucketOwnerEnforced`, public access block), versionado,
  SSE-KMS com CMK dedicada e bucket key, política que nega transporte sem TLS, TLS < 1.2 e
  `PutObject` com outro algoritmo ou outra chave. Em prod, Object Lock em modo GOVERNANCE: CDR
  e ledger arquivados não podem ser reescritos nem apagados antes do prazo (integridade do
  registro de faturamento para conciliação e auditoria).
- **Role IRSA do OCS** confiável apenas para `system:serviceaccount:ocs:ocs`, só com
  `s3:PutObject` no prefixo `ocs/` (sem leitura, listagem ou deleção), uso da CMK restrito a
  chamadas do S3 para este bucket e, em prod e dev, somente através do endpoint S3 da VPC
  (`aws:SourceVpce`).
- **Guarda de conta:** `allowed_account_ids` no provider; um plan de prod com credenciais de
  outra conta falha antes de ler qualquer recurso.
- **Prod recusa Spot no node group `charging`** (validação): reclaim com 2 minutos de aviso
  derruba peers Diameter que guardam sessões em memória.

### Riscos aceitos

O job `IaC scan (Trivy config)` reprova qualquer achado CRITICAL/HIGH. As exceções abaixo são
explícitas, ficam num comentário `#trivy:ignore:<id>:exp:<data>` em cima do bloco `module` que
as causa e expiram: na data, o CI volta a reprovar e a decisão precisa ser refeita.

| Achado | Onde | Por que é aceito | Como seria removido |
|---|---|---|---|
| AWS-0040, endpoint público da API do EKS | só `envs/dev` | Acesso dos engenheiros sem VPN; liberado apenas para `endpoint_public_access_cidrs`, e a validação recusa `0.0.0.0/0`. Prod mantém o endpoint desligado e continua coberto pelo scanner | Client VPN ou port-forward via SSM até o endpoint privado |
| AWS-0104, egress dos nós para `0.0.0.0/0` | `modules/eks` (regra `egress_all` do módulo) | Os nós baixam imagens e chamam as APIs da AWS pelo NAT; o S3 já sai pelo endpoint gateway | Endpoints de interface para ECR, STS, EC2, CloudWatch Logs e SSM e uma lista de egress explícita no lugar das regras recomendadas do módulo |

## Custos

| Item | dev | prod | Observação |
|---|---|---|---|
| NAT gateway | 1 | 3 | Cobrança por hora e por GB processado; o endpoint S3 gateway (gratuito) tira do NAT as camadas de imagem do ECR e o upload do arquivo de CDR |
| Node group `charging` | Spot, 4 tipos | On-Demand `c6i.xlarge` × 3+ | Diversificar tipos reduz interrupções de Spot em dev |
| Control plane EKS | 1 | 1 | Versão fora do suporte padrão passa a cobrar suporte estendido: planeje os upgrades |
| Flow Logs (`ALL`, 60 s) | 14 dias | 90 dias | Ingestão no CloudWatch é cobrada por GB; para retenção longa, envie para S3 |
| NLB cross-zone | — | — | Tráfego entre AZs é cobrado; o ganho é distribuição uniforme quando o cliente fixa um IP zonal |
| Arquivo de CDR | 30 d Standard, expira em 120 d | 90 d Standard → Glacier IR, 5 anos | Glacier IR cobra mínimo de 90 dias (validado por precondition) |
| KMS | 2 CMKs | 2 CMKs | Bucket key reduz drasticamente as chamadas KMS de muitos arquivos pequenos |

## Uso

Pré-requisitos: Terraform ≥ 1.6, credenciais da conta alvo, bucket de state e tabela
DynamoDB de lock criados por um stack de bootstrap.

```bash
cd deploy/terraform/envs/prod
cp terraform.tfvars.example terraform.tfvars     # não versionar
cat > backend.hcl <<'EOF'
bucket         = "<bucket de state da conta>"
region         = "sa-east-1"
dynamodb_table = "<tabela de lock>"
EOF

terraform init -backend-config=backend.hcl
terraform fmt -check -recursive ../..
tflint --init --config "$(git rev-parse --show-toplevel)/deploy/terraform/.tflint.hcl"
tflint --recursive --config "$(git rev-parse --show-toplevel)/deploy/terraform/.tflint.hcl"
terraform validate
terraform plan -out=tfplan
terraform apply tfplan
```

Versione o `.terraform.lock.hcl` gerado pelo `init` (hashes dos providers). No CI, as
verificações de Terraform (`fmt -check` e `validate` de cada ambiente) são as mesmas do `make tf-validate`.

Depois do apply:

```bash
$(terraform output -raw kubeconfig_command)
terraform output -raw helm_values > /tmp/infra-values.yaml   # role IRSA, CIDRs, nodeSelector
helm upgrade --install ocs ../../../helm/ocs -n ocs --create-namespace \
  -f /tmp/infra-values.yaml -f /tmp/ocs-prod.yaml
```

Fora deste stack, por decisão: AWS Load Balancer Controller (≥ 2.6) e kube-prometheus-stack
(instalados via Helm no bootstrap do cluster), banco Oracle, TGW e Direct Connect (conta de
rede).

## Análise de tráfego com Flow Logs

O formato customizado inclui `tcp-flags` (SYN=2, RST=4, FIN=1, SYN-ACK=18, agregados por OR
na janela), `pkt-srcaddr`/`pkt-dstaddr` (origem real atrás do NLB) e `traffic-path`. Consulta
no CloudWatch Logs Insights para rejeições na porta Diameter:

```
parse @message "* * * * * * * * * * * * * * * * * * * * * *" as version, account_id,
  interface_id, srcaddr, dstaddr, srcport, dstport, protocol, packets, bytes, start, end,
  action, log_status, vpc_id, subnet_id, az_id, tcp_flags, pkt_srcaddr, pkt_dstaddr,
  flow_direction, traffic_path
| filter dstport = 3868
| stats count(*) as flows, sum(packets) as pkts by pkt_srcaddr, action, tcp_flags
| sort flows desc
```

Leitura rápida: `REJECT` vindo de um CIDR do núcleo aponta para SG/NACL; `ACCEPT` com
`tcp_flags=2` repetido e sem SYN-ACK na volta indica o pod não respondendo (ou NetworkPolicy
descartando, que o Flow Log não enxerga); `tcp_flags` com RST indica porta fechada ou peer
derrubando a conexão. A árvore de decisão completa está em
`docs/runbooks/network-triage.md`.
