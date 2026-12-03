# Registros de decisão de arquitetura (ADR)

Cada ADR registra uma decisão que não é óbvia lendo o código: o contexto, o que foi decidido, o que
foi descartado e o custo assumido. Formato curto, no estilo de Michael Nygard. Uma decisão revista
ganha um ADR novo que substitui o antigo; o antigo fica, marcado como substituído.

| # | Decisão | Status |
|---|---|---|
| [0001](0001-stdlib-only-runtime.md) | Runtime só com a biblioteca padrão do Python | aceito |
| [0002](0002-two-phase-reservation-optimistic-locking.md) | Reserva em duas fases sobre um agregado com controle otimista | aceito |
| [0003](0003-dra-subscriber-affinity-and-failover.md) | DRA com afinidade por assinante e failover só em perda de conexão | aceito |
| [0004](0004-sli-at-the-edge-multiwindow-burn-rate.md) | SLI medido na borda e alertas multi-janela por burn rate | aceito |
| [0005](0005-ocs-as-statefulset.md) | OCS como StatefulSet: identidade Diameter estável | aceito |
| [0006](0006-nchf-http11-subset.md) | Nchf como subconjunto JSON sobre HTTP/1.1 | aceito (laboratório) |
| [0007](0007-single-process-demo.md) | Demo pública num processo atrás de uma porta HTTP | aceito |
