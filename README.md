# OCS SRE Platform

[![ci](https://github.com/JulianoVinceCampos/ocs-sre-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/JulianoVinceCampos/ocs-sre-platform/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![runtime deps: 0](https://img.shields.io/badge/runtime%20deps-0-brightgreen)
[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/JulianoVinceCampos/ocs-sre-platform)
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/JulianoVinceCampos/ocs-sre-platform)

**Tarifação online (OCS) para telecom, operada como um serviço de SRE.** Um Online Charging
System com Diameter Gy/Ro e 5G Nchf, um Diameter Routing Agent na frente de dois nós, e toda a
camada de operação em volta: SLOs com burn rate, runbooks, Prometheus e Grafana, Helm e
Terraform, troubleshooting de rede e de Oracle, garantia de receita e gestão de SLA de fornecedor.

Tudo roda de verdade. A console web abaixo não é um mock: cada clique gera mensagens Diameter
reais entre processos reais, e o caos derruba nós de verdade.

**Demo ao vivo: <https://ocs-sre-platform.onrender.com>.** Assuma o plantão, ache o nó doente e
entre no ranking. O servidor é gratuito e hiberna sem visitas, então o primeiro acesso pode levar
até um minuto.

## Por que este projeto existe

**O problema.** No pré-pago, a rede pergunta ao OCS antes de deixar o cliente usar cada MB, minuto
ou SMS: uma mensagem Diameter (CCR) no 4G ou uma chamada HTTP (Nchf) no 5G, com resposta em
milissegundos, milhares de vezes por segundo. Se o OCS demora ou cai, o gateway aplica o
Credit-Control-Failure-Handling: ou derruba a sessão (cliente sem serviço, reclamação,
cancelamento) ou deixa passar sem cobrar (receita perdida). Nenhuma das duas é boa. O caminho é
evitar a falha e, quando ela acontece, perceber e recuperar em segundos.

**A solução.** Um DRA com failover na frente de dois nós OCS; SLOs medidos na borda, onde o cliente
sente; alertas por burn rate que paginam rápido numa falha séria e não acordam ninguém por ruído;
runbook ligado a cada alerta; CDRs conciliados com o saldo para garantir a receita.

**A prova, ao vivo.** A console mostra tudo isso acontecendo, em tempo real e para quem estiver com
ela aberta:

- **Impacto no negócio**: receita tarifada por minuto, receita em risco, clientes afetados e a mesma
  proporção projetada sobre uma operadora de R$ 1 bi/ano de receita pré-paga.
- **Incidentes com MTTD e MTTR**: o incidente abre quando o SLI medido no DRA sai do normal por
  alguns segundos, é "detectado" quando o alerta de página dispara e fecha depois de 10 s de SLI
  normal. O postmortem sem culpados sai pronto, com linha do tempo, quem agiu e o que fazer em
  seguida, para copiar em Markdown.
- **Desafio do plantão**: você assume o pager, uma falha é injetada num nó sem dizer qual, e o
  cronômetro corre até alguém curar o nó certo pelos sinais (erros e latência por nó, alertas,
  runbook). Curar o nó errado custa +20 s. Os 10 melhores tempos ficam no ranking, e o resultado
  pode ser compartilhado.
- **Tempo real**: um quadro por segundo via Server-Sent Events. Cada visitante recebe um apelido
  anônimo (por exemplo, "Quati Brilhante"), vê quantas pessoas estão com a console aberta e é
  avisado quando outra pessoa quebra ou conserta algo.
- **Entrada em 3D e a Giga**: a tela de entrada mostra a rede em 3D (torres, DRA e os dois OCS)
  movida pelo tráfego real, com quatro usuários de demonstração fictícios, cada um com uma missão
  (plantonista, SRE, gerente de operações, analista de receita). A senha é a mesma para todos e
  aparece na tela: é a porta de entrada da demo, não controle de acesso. Dentro da console, a
  Giga, uma assistente em 3D, faz o tour guiado de cada página, explica o que está acontecendo
  agora e avisa quando um incidente abre ou fecha, mudando de cor junto com a plataforma.

<p align="center">
  <img src="docs/img/painel.png" alt="Visão geral da console durante um incidente: banner do incidente detectado pelo alerta de burn rate, impacto no negócio em R$ e KPIs ao vivo" width="64%">
  <img src="docs/img/mobile-simulador.jpg" alt="Simulador no celular: diagrama de sequência CCR/CCA" width="26%">
</p>

## Experimente em um minuto

```bash
docker build -t ocs-sre-platform .
docker run --rm -p 8000:8000 ocs-sre-platform
# abra http://localhost:8000
```

Sem Docker, com Python 3.11 ou mais novo e **nenhuma dependência**:

```bash
PYTHONPATH=src python3 -m ocs.demo.app     # console em http://localhost:8000
bash scripts/demo.sh                       # e2e sem interface: 2 OCS + DRA + carga + pcap + conciliação
```

Para publicar de graça (Render, Koyeb, Codespaces) ou num Space pago do Hugging Face, veja
[docs/deploy/free-hosting.md](docs/deploy/free-hosting.md).

### O que dá para fazer na console

A console segue o layout de um sistema de operação de verdade: menu lateral por área
(Monitoramento, Operação, Diagnóstico), busca de assinante por MSISDN na barra superior (atalho
`/`), sino com a contagem de alertas disparados, barra de estado com nós no ar e upstreams do
DRA, detalhes em painel lateral, tema claro e escuro e navegação inferior no celular.

| Página | O que acontece por baixo |
|---|---|
| **Visão geral** | Tráfego Poisson de dados, voz e SMS passa pelo DRA; impacto no negócio em R$; KPIs com sparklines (vazão, SLI de sucesso, p99, receita), gráfico de tráfego com tooltip, topologia, saúde de cada nó (erros e lentas nos últimos 10 s, sessões, peers, falhas injetadas, participação no tráfego), receita por zona e Result-Codes |
| **SLO e alertas** | Error budget e burn rate multi-janela por SLO; tabela de alertas com severidade (page/ticket) e link para o runbook; histórico de incidentes com MTTD, MTTR e postmortem |
| **Assinantes** | Tabela com saldo, franquias e reservas; o painel do assinante mostra buckets, reservas abertas, ledger e CDRs, com recarga e suspensão que valem no próximo CCR (4010, 4012) |
| **Simulador de rede** | Você é o PGW: abre uma sessão Gy (CCR-I/U/T), manda SMS ou consulta preço (CCR-E), ou faz o mesmo fluxo pelo Nchf 5G. Diagrama de sequência com cada AVP decodificado, Validity-Time, Final-Unit-Indication, Tariff-Time-Change |
| **Caos e carga** | Desafio do plantão com ranking; derrube, drene ou corte a conexão de um nó, injete latência ou erros 5012 e veja os alertas de página dispararem; teste de carga com captura pcap baixável para o Wireshark |
| **Ferramentas** | `ocs-netprobe` (DNS → TCP → CER → DWR com TCP_INFO do kernel), garantia de receita, métricas Prometheus, logs JSON, catálogo tarifário, calculadora de error budget, apuração de SLA de fornecedor, Oracle doctor |

<p align="center">
  <img src="docs/img/sre.png" alt="SLO e alertas: error budget esgotado, burn rate por janela e alertas de página com runbook" width="90%">
</p>

## Competências e onde estão as provas

| Tema | Evidência no código | Onde |
|---|---|---|
| **Plataformas OCS, tarifação e monetização** | SBCF, EBCF, ABMF e RF separados; reserva em duas fases; franquia antes do saldo; tarifação incremental por zona, faixa horária e cadência; CDR e ledger; estorno, consulta de saldo e de preço | [`src/ocs/charging/`](src/ocs/charging/), [`config/tariffs.toml`](config/tariffs.toml), [fluxos](docs/architecture/telecom-core.md) |
| **Arquitetura de Core Mobile** | Codec Diameter (RFC 6733) e DCCA (RFC 4006, TS 32.299) do zero; CER/CEA, DWR/DWA, DPR/DPA; MSCC com RSU/GSU/USU; Nchf_ConvergedCharging (TS 32.291); DRA com Route-Record e detecção de laço | [`src/ocs/diameter/`](src/ocs/diameter/), [`src/ocs/interfaces/`](src/ocs/interfaces/), [`src/ocs/dra/`](src/ocs/dra/) |
| **TCP/IP: balanceamento, DNS, firewall, roteamento, análise de tráfego** | DRA como balanceador L7 com afinidade (rendezvous hashing) e failover; netprobe que separa DNS, RST (porta fechada) e SYN sem resposta (firewall); leitor pcap/pcapng com remontagem TCP; scripts de triagem e captura | [`src/ocs/tools/`](src/ocs/tools/), [`scripts/`](scripts/), [runbook de rede](docs/runbooks/network-triage.md) |
| **Observabilidade e APM** | Métricas Prometheus próprias; 28 regras de gravação e 15 alertas com burn rate multi-janela; dashboards Grafana; Alertmanager; logs JSON com MSISDN mascarado e consultas prontas para Elastic, Splunk, Loki e Dynatrace | [`deploy/helm/ocs/files/`](deploy/helm/ocs/files/), [`deploy/observability/`](deploy/observability/), [consultas](docs/observability/log-queries.md) |
| **Cloud, Kubernetes, contêineres e IaC** | Imagem não-root e somente leitura; Helm com StatefulSet, PDB, HPA, NetworkPolicy, PodMonitor e PrometheusRule; Terraform para VPC, EKS e arquivo de CDR em S3 com Object Lock e KMS; experimentos Chaos Mesh | [`Dockerfile`](Dockerfile), [`deploy/helm/ocs/`](deploy/helm/ocs/), [`deploy/terraform/`](deploy/terraform/), [`deploy/chaos/`](deploy/chaos/) |
| **DevOps, DevSecOps e engenharia de plataforma** | CI com ruff, mypy estrito, testes em 3.11 a 3.13, e2e, shellcheck, bandit, gitleaks, Trivy de imagem e de IaC, SBOM, kubeconform, tflint, CodeQL e integração com Oracle 23ai Free; release multi-arquitetura assinada com cosign, atestado SLSA e chart OCI assinado | [`.github/workflows/`](.github/workflows/), [`.pre-commit-config.yaml`](.pre-commit-config.yaml) |
| **Python, Shell e Linux de missão crítica** | asyncio só com a biblioteca padrão; desligamento gracioso (SIGTERM → readiness 503 → DPR → drenagem); TCP_INFO via `getsockopt`; scripts bash com `set -euo pipefail` | [`src/ocs/server.py`](src/ocs/server.py), [`scripts/`](scripts/) |
| **Troubleshooting de performance Oracle** | Esquema com controle otimista, pacote PL/SQL, job de housekeeping, coleta de estatísticas; 13 consultas de diagnóstico (top SQL, esperas, bloqueios, log file sync, mudança de plano); `ocs-oracle-doctor` com heurísticas testadas | [`db/oracle/`](db/oracle/), [`src/ocs/tools/oracle_doctor.py`](src/ocs/tools/oracle_doctor.py), [runbook](docs/runbooks/oracle-performance.md) |
| **Transformação de operação tradicional para SRE** | Plano de transformação com inventário de toil, política de SLO e error budget, on-call, modelo de postmortem e um game day documentado; runbooks ligados a cada alerta | [`docs/sre/`](docs/sre/), [`docs/runbooks/`](docs/runbooks/) |
| **Gestão de fornecedores e contratos** | `ocs-vendor-sla` apura disponibilidade, prazos de resposta e restauração, créditos por faixa com teto e pauta da reunião mensal; modelo de governança | [`src/ocs/sre/vendor_sla.py`](src/ocs/sre/vendor_sla.py), [`examples/vendor-sla/`](examples/vendor-sla/), [governança](docs/sre/vendor-governance.md) |

As decisões que não são óbvias pelo código estão nos [ADRs](docs/adr/).

## Arquitetura

```mermaid
flowchart LR
  subgraph Clientes
    PGW[PGW / PCEF<br>Gy]
    SMSC[SMSC / IMS AS<br>Ro]
    SMF[SMF 5G<br>Nchf]
  end
  PGW --> DRA
  SMSC --> DRA
  DRA[DRA<br>afinidade HRW, failover,<br>Route-Record] --> OCSA[ocs-0]
  DRA --> OCSB[ocs-1]
  SMF -->|HTTP JSON| OCSA
  subgraph OCS[OCS: SBCF + EBCF + RF + ABMF]
    OCSA
    OCSB
  end
  OCSA --> STORE[(Saldo<br>memória ou Oracle)]
  OCSB --> STORE
  OCSA --> FILES[(CDR e ledger<br>JSON Lines)]
  OCSB --> FILES
  FILES --> RA[ocs-ra<br>garantia de receita]
  PROM[Prometheus] -. scrape .-> DRA
  PROM -. scrape .-> OCSA
  PROM -. scrape .-> OCSB
  PROM --> AM[Alertmanager] --> RUN[runbooks]
  PROM --> GRAF[Grafana]
```

Detalhes: [fluxos de chamada](docs/architecture/telecom-core.md) e
[contratos de interface](docs/architecture/interfaces.md) (portas, variáveis, métricas, CLIs).

## Ferramentas de linha de comando

| Comando | Para que serve |
|---|---|
| `ocs-server` | Nó OCS: Gy/Ro na 3868, Nchf na 8080, métricas e probes na 9300 |
| `ocs-dra` | Diameter Routing Agent com descoberta por DNS (Service headless) |
| `ocs-loadgen` | Gerador de carga Gy/Ro (dados, voz, SMS, roaming) com captura pcap |
| `ocs-pcap` | Análise de captura: comandos, Result-Codes, latência pedido→resposta, sem resposta, lacunas TCP |
| `ocs-netprobe` | Diagnóstico por camada com código de saída por tipo de falha |
| `ocs-ra` | Conciliação CDR × ledger |
| `ocs-slo` | Relatório de SLO, gate de deploy e calculadora de error budget sobre o Prometheus |
| `ocs-vendor-sla` | Apuração mensal de SLA de fornecedor |
| `ocs-oracle-doctor` / `ocs-oracle-schema` | Diagnóstico de performance e aplicação do esquema Oracle |
| `ocs-demo` | A console web com a plataforma inteira num processo |

## Laboratório completo

```bash
docker compose up -d --build                      # 2 OCS + DRA + Prometheus + Alertmanager + Grafana
docker compose --profile load run --rm loadgen    # carga Gy pelo DRA, pcap no volume
docker compose --profile oracle up -d             # Oracle 23ai Free + esquema + OCS sobre Oracle
```

Grafana em http://127.0.0.1:3000, Prometheus em http://127.0.0.1:9090. Kubernetes:
`helm install ocs deploy/helm/ocs` ([chart](deploy/helm/ocs/README.md)); AWS:
[`deploy/terraform/`](deploy/terraform/README.md).

## Testes e qualidade

```bash
make test        # unittest: domínio, codec, sessões, DRA ponta a ponta, ferramentas e a console
make demo        # e2e com os CLIs reais em processos separados
make check       # ruff + mypy --strict + testes (depois de make install)
```

Os testes ponta a ponta sobem DRA e dois nós sobre TCP real e conferem failover, 3002 com
Destination-Host, 5005 com Failed-AVP, laço 3005, Nchf, análise do pcap sem erros e conciliação de
receita sem divergência.

## Estrutura

```
src/ocs/
  charging/       SBCF, EBCF, ABMF, RF, CDR e ledger
  diameter/       codec, dicionário de AVPs, peer (CER/DWR/DPR)
  dra/            proxy e decisões de roteamento
  interfaces/     adaptadores Gy/Ro e Nchf
  observability/  métricas, logs JSON, servidor HTTP
  store/          saldo em memória e no Oracle
  sre/            SLO e SLA de fornecedor
  tools/          loadgen, pcap, netprobe, garantia de receita, Oracle doctor
  demo/           console web (API + HTML/CSS/JS sem build)
config/           plano tarifário, assinantes de demonstração, SLOs
db/oracle/        esquema, PL/SQL e consultas de diagnóstico
deploy/           Helm, Terraform, observabilidade, Chaos Mesh, Render e Hugging Face
docs/             arquitetura, ADRs, SRE, runbooks, observabilidade, publicação
scripts/          e2e, game day, triagem de rede e de Kubernetes, captura Diameter
```

## Limitações conhecidas

Simplificações conscientes de laboratório, para não vender o que o projeto não é:

- **Nchf** é um subconjunto JSON sobre HTTP/1.1, sem HTTP/2, mTLS nem OAuth2 do NRF ([ADR 0006](docs/adr/0006-nchf-http11-subset.md)).
- **Diameter sem TLS/DTLS** e sem SCTP; transporte TCP.
- O store padrão é **em memória**; o store Oracle é testado com um banco Oracle 23ai Free no CI, não
  em carga de produção.
- O Oracle doctor da console usa um **snapshot sintético** rotulado como tal; com um banco real ele
  roda contra as views `V$` e, quando licenciado, ASH.
- Na demo os dois nós dividem um processo e uma CPU: a latência ali não é medida de desempenho.
- Os valores em R$ da demo são pequenos porque o tráfego é de poucas sessões por segundo; a linha
  "na escala de uma operadora" é uma **projeção** da mesma proporção, não um dado real.
- Incidentes, ranking e apelidos ficam **em memória** e somem quando o contêiner reinicia.
- Contrato, fornecedor e incidentes do exemplo de SLA são **fictícios**.

## Licença

[MIT](LICENSE)
