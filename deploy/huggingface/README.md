---
title: OCS SRE Platform
emoji: 📶
colorFrom: blue
colorTo: purple
sdk: docker
app_port: 8000
pinned: false
license: mit
short_description: Live on-call challenge on a real telecom charging system
---

Console web do [ocs-sre-platform](https://github.com/JulianoVinceCampos/ocs-sre-platform).

No pré-pago, cada MB, minuto e SMS é autorizado em milissegundos por um sistema de tarifação
online (OCS). Quando ele falha, a operadora perde receita ou perde o cliente. Aqui roda um de
verdade, ao vivo: dois nós OCS, um DRA com failover, tráfego Diameter real, SLOs com burn rate,
impacto em R$, incidentes com MTTD/MTTR e postmortem. Assuma o plantão, ache o nó doente e entre
no ranking.
