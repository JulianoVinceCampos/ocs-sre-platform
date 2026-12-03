# 0007. Demo pública num processo atrás de uma porta HTTP

**Status:** aceito

## Contexto

Quem avalia o projeto pelo GitHub não vai subir um cluster Kubernetes. Hospedagens gratuitas
(Render, Hugging Face Spaces, Koyeb) oferecem um contêiner com uma porta HTTP pública, pouca memória
e hibernação por inatividade. Ainda assim a demo precisa ser real: tráfego Diameter de verdade,
falhas de verdade, métricas de verdade.

## Decisão

- `ocs-demo` sobe num único processo asyncio: dois `OcsNode` reais compartilhando um store em
  memória, o `Dra` real na frente deles, tráfego de fundo Poisson pelo DRA, simulador interativo,
  teste de carga com captura pcap, injeção de falhas e as ferramentas de operação.
- Tudo atrás de **uma porta** (`$PORT`): console web sem build (HTML, CSS e JS puros) e uma API JSON.
  As portas internas (Diameter 3868, métricas 9300 a 9302) continuam abertas para uso local.
- O SLI é medido por requisição no DRA, com janelas comprimidas ([0004](0004-sli-at-the-edge-multiwindow-burn-rate.md)).
- **Higiene para ficar no ar sozinha**: buffers com limite, estatísticas do gerador zeradas a cada
  30 s, recarga automática de assinantes sintéticos, poda de arquivos com mais de 3 horas, limite no
  teste de carga e auto-cura 10 minutos depois da última ação de caos.
- **Imagem única**: `CMD ["ocs-demo"]` por padrão; Helm e compose sempre declaram o papel
  (`ocs-server`, `ocs-dra`, `ocs-loadgen`). O Dockerfile usa só instruções clássicas para compilar
  em qualquer builder.

## Consequências

- Dois nós no mesmo processo dividem a CPU: a latência da demo não é referência de desempenho. O
  teste de carga sério é o `ocs-loadgen` contra o compose ou o cluster.
- O estado se perde a cada reinício, o que é aceitável para uma demonstração.
- Instruções de publicação em [docs/deploy/free-hosting.md](../deploy/free-hosting.md).
