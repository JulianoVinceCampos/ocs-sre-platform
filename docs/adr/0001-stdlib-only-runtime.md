# 0001. Runtime só com a biblioteca padrão do Python

**Status:** aceito

## Contexto

Um OCS fica no caminho de toda a receita pré-paga. Cada dependência de terceiros no runtime é
superfície de ataque, risco de cadeia de suprimentos e uma atualização a mais para acompanhar. O
protocolo (Diameter, RFC 6733) é binário e simples de codificar; HTTP/1.1, JSON, TOML, asyncio e
`struct` já estão na biblioteca padrão.

## Decisão

O pacote não declara dependências obrigatórias (`dependencies = []` no `pyproject.toml`). Codec
Diameter, servidor HTTP de métricas, exposição Prometheus, logs JSON, leitor pcap/pcapng e o gerador
de carga são escritos sobre a biblioteca padrão. O driver Oracle (`python-oracledb`, modo thin) é um
extra opcional (`pip install .[oracle]`, `EXTRAS=oracle` na imagem).

## Alternativas descartadas

- **python-diameter / freeDiameter**: bibliotecas maduras, mas escondem justamente o que o projeto
  quer mostrar (cabeçalho, flags, AVPs agrupados, Failed-AVP, Route-Record).
- **prometheus_client, FastAPI**: convenientes, mas trazem dependências transitivas para algo que
  ocupa poucas centenas de linhas.

## Consequências

- Imagem pequena, SBOM curto e varredura Trivy quase sem ruído.
- O codec precisa de testes próprios contra exemplos das RFCs (`tests/test_diameter_codec.py`) e de
  validação com tráfego real (pcap aberto no Wireshark).
- Em produção, HTTP/2 e TLS da SBI 5G exigiriam dependências; ver [0006](0006-nchf-http11-subset.md).
