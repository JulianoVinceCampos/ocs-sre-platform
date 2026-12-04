# Publicar a console em hospedagem gratuita

A imagem tem um único comando padrão, `ocs-demo`, que sobe a plataforma inteira num processo:
dois nós OCS, o DRA, tráfego de fundo, simulador, caos, SLOs e as ferramentas. Tudo fica atrás de
**uma porta HTTP** (`$PORT`, padrão 8000), que é o que as plataformas gratuitas oferecem.

| Opção | Custo | O que você ganha | Limitações |
|---|---|---|---|
| `docker run` local | zero | tudo, inclusive Diameter na 3868 e métricas na 9300 | só na sua máquina |
| GitHub Codespaces | cota mensal gratuita da conta pessoal | ambiente de desenvolvimento com a console aberta | consome a cota enquanto estiver ligado |
| Render (plano free) | zero | URL pública com HTTPS, deploy a cada push; é onde roda a [demo pública](https://ocs-sre-platform.onrender.com) | hiberna após 15 min sem visitas; o primeiro acesso leva cerca de 50 s |
| Koyeb (instância free) | zero | URL pública, build a partir do GitHub | recursos pequenos; consulte as regras atuais |
| Hugging Face Spaces (Docker) | plano pago (PRO) | URL pública, roda a imagem publicada no GHCR | em dezembro de 2026 só Spaces Static eram gratuitos, e a console precisa de um servidor |

Os limites dos planos gratuitos mudam com o tempo. Confira a página de preços do provedor antes de
divulgar a URL.

## O que muda numa plataforma pública

- Só a porta HTTP fica exposta. Diameter (3868) e as portas de métricas (9300 a 9302) continuam
  funcionando dentro do contêiner, e a console mostra tudo o que passa por elas.
- O estado é efêmero: CDRs, ledger e saldos recomeçam a cada reinício. A plataforma não guarda nada
  que precise sobreviver.
- Qualquer visitante pode derrubar nós. A **auto-cura** (`OCS_DEMO_AUTOHEAL`, 600 s por padrão)
  reinicia os nós e remove as falhas injetadas 10 minutos depois da última ação de caos.
- O teste de carga é limitado a 3.000 sessões e 100 conexões simultâneas por execução.
- Assinantes sintéticos sem saldo recebem recarga automática, então o tráfego de fundo não
  degenera em 4012 com o passar das horas.
- As ações têm **limite por visitante e global** (por minuto): caos e tráfego 20 por visitante e 240
  no total, desafio do plantão 4 e 30, teste de carga 3 e 10, demais escritas 120 e 1.500. Acima
  disso a API responde 429 com `Retry-After`. O visitante é identificado pelo primeiro endereço de
  `X-Forwarded-For`, que as plataformas acima preenchem.
- Durante o desafio do plantão só **Curar** é aceito, e a auto-cura espera o desafio acabar.

## Tempo real e prévia de link

A console recebe um quadro por segundo em `GET /api/stream` (Server-Sent Events). Funciona atrás
dos proxies de Render, Hugging Face e Koyeb sem configuração: a resposta sai com
`Cache-Control: no-cache, no-transform` e `X-Accel-Buffering: no`, manda `: keep-alive` a cada
15 s e fecha depois de 10 minutos (o navegador reconecta sozinho em 3 s). São no máximo 300
conexões simultâneas; acima disso, e se o proxy cortar o stream, a console passa a consultar
`/api/pulse` a cada 2 s, sem o visitante perceber. Para forçar esse modo (um proxy que segura o
stream, ou capturas de tela headless, que não terminam com um stream aberto), abra
`$URL/?poll`. Para capturar a console sem passar pela tela de entrada e sem os balões da Giga,
acrescente `nologin`: `$URL/?poll&nologin`.

As tags Open Graph (`og:title`, `og:description`, `og:image` com `static/og.png` 1200×630) usam o
endereço por onde a página foi pedida, para que LinkedIn, WhatsApp e Slack mostrem a prévia. No
Hugging Face, divulgue o endereço direto do Space (`https://<conta>-<space>.hf.space`), não a
página `huggingface.co/spaces/...`, que envolve a console num iframe e tem a própria prévia.

## Variáveis de ambiente

| Variável | Padrão | Uso |
|---|---|---|
| `PORT` | `8000` | porta HTTP da console |
| `HOST` | `0.0.0.0` | endereço de escuta da console |
| `OCS_DEMO_DATA` | `/app/var/demo` na imagem | CDRs, ledger e pcap; cai para `/tmp/ocs-demo` se não houver permissão de escrita |
| `OCS_DEMO_TRAFFIC` | `3` | sessões de fundo iniciadas por segundo (0 desliga) |
| `OCS_DEMO_SYNTHETIC` | `300` | assinantes sintéticos além dos quatro de demonstração |
| `OCS_DEMO_AUTOHEAL` | `600` | segundos sem caos até a auto-cura (0 desliga) |
| `OCS_DEMO_DIAMETER` | `0.0.0.0:3868` | onde o DRA da demo escuta |
| `OCS_DEMO_ADMIN` | `9301,9302,9300` | portas de métricas de ocs-a, ocs-b e DRA (`off` desliga) |
| `OCS_DEMO_REPO_URL` | `https://github.com/JulianoVinceCampos/ocs-sre-platform` | links da console para o código e os runbooks |

## Local

```bash
docker build -t ocs-sre-platform .
docker run --rm -p 8000:8000 -p 3868:3868 -p 9300:9300 ocs-sre-platform
# http://localhost:8000
# Diameter de fora:   ocs-loadgen --target 127.0.0.1:3868 --sessions 500 --pcap gy.pcap
# Métricas do DRA:    curl -s localhost:9300/metrics | grep dra_
```

Com compose, `docker compose up --build demo` sobe só a console (porta 8000, Diameter em 3870).
O laboratório completo com Prometheus, Alertmanager e Grafana continua sendo `docker compose up -d`.

Sem Docker, com Python 3.11 ou mais novo:

```bash
pip install -e .
ocs-demo        # a partir da raiz do repositório
```

## GitHub Codespaces

O repositório tem `.devcontainer/devcontainer.json`. Em **Code → Codespaces → Create codespace**, o
ambiente instala o projeto, executa `ocs-demo` no terminal e abre a porta 8000 no navegador. Desligue
o codespace quando terminar para não gastar a cota.

## Render

1. Em [render.com](https://render.com), **New → Blueprint** e selecione o repositório (ou use o
   botão **Deploy to Render** do README). O arquivo `render.yaml` define um web service Docker no
   plano `free`, com health check em `/healthz`.
2. Ajuste `OCS_DEMO_REPO_URL` para o seu repositório.
3. Cada push na branch padrão gera um novo deploy.

Alternativa sem Blueprint: **New → Web Service → Docker**, porta 8000, health check `/healthz`.

O plano free hiberna o serviço depois de 15 minutos sem visitas, e o primeiro acesso seguinte
espera ele acordar (cerca de 50 s). Antes de divulgar o link, abra a URL uma vez. As 750 horas
mensais do plano são divididas entre todos os serviços free da conta.

## Hugging Face Spaces

Em dezembro de 2026, Spaces com SDK Docker ou Gradio exigiam o plano pago (PRO): a tela de
criação só oferecia Static de graça, e Static serve apenas arquivos, sem o servidor da console.
Com o plano pago, o Space roda a imagem que o workflow `release.yml` publica no GHCR quando você
cria uma tag `v*`.

1. Crie a tag e publique a imagem: `git tag v0.1.0 && git push origin v0.1.0`.
2. Confira que o pacote é público: num repositório público ele herda a visibilidade. Se não for,
   no GitHub, em **Packages → ocs-sre-platform → Package settings**, deixe o pacote **público**.
3. Crie um Space com SDK **Docker** (hardware CPU basic).
4. Copie `deploy/huggingface/Dockerfile` e `deploy/huggingface/README.md` para a raiz do Space,
   e faça o push. Num fork, troque `julianovincecampos` (imagem, sempre minúsculo) e
   `JulianoVinceCampos` (URL do repositório) pela sua conta.

O Space executa o contêiner com UID 1000. A demo detecta que não pode escrever em `/app/var` e usa
`/tmp/ocs-demo`.

## Koyeb

**Create Web Service → GitHub**, builder **Dockerfile**, porta **8000** (HTTP), health check
`/healthz`, instância gratuita. Também dá para apontar para a imagem pública do GHCR em vez de
compilar a partir do código.

## Conferir o deploy

```bash
URL=https://sua-url
curl -fsS $URL/healthz                 # ok
curl -fsSI $URL/healthz                # HEAD também responde 200, para monitores de uptime
curl -fsS $URL/readyz                  # ready (há pelo menos um OCS conectado ao DRA)
curl -fsS $URL/api/overview | head -c 300
curl -fsSN --max-time 4 $URL/api/stream | head -c 400   # event: hello e um quadro por segundo
curl -fsS $URL/ | grep -o 'og:image" content="[^"]*'     # deve começar com a URL pública
```

Na console, a página **Visão geral** deve mostrar vazão acima de zero em poucos segundos, os dois
nós em verde na topologia, "OCS 2/2 no ar" na barra de estado e "ao vivo" no topo. Para conferir a
prévia antes de postar, cole a URL no
[Post Inspector do LinkedIn](https://www.linkedin.com/post-inspector/).
