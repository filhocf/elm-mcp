# SPEC — Paginação transparente e sessão em consultas longas

**Status:** em gate (#98 em G4/GREEN) · **Release:** v0.6.0 · **RFC-mãe:** RFC-001 §5 · **Onda:** W2
**Classe:** transversal. Origem: lacunas de uso real (SPEC-005 do DAIA): limite de 50 itens por consulta e sessão que expira no meio de um lote.

## Meta
Consultas OSLC devolvem o que o chamador pediu (até um limite explícito), seguindo a paginação do servidor, e sobrevivem à expiração de sessão no meio do lote sem duplicar nem perder itens.

## Critério de aceite (EARS)
- QUANDO `query_resources` (e as tools que a usam) receber `limit`, o sistema DEVE seguir `oslc:nextPage` (ou `rdfs:member` + `oslc:ResponseInfo/nextPage`) até reunir `limit` itens ou esgotar as páginas.
- QUANDO `limit` não for informado, o sistema DEVE aplicar um limite padrão de 50 itens (comportamento atual) e DEVE sinalizar `truncated: true` se existir próxima página.
- O sistema NÃO DEVE retornar mais de `limit` itens nem o mesmo item duas vezes.
- QUANDO a sessão expirar durante a paginação (401 ou redirecionamento ao login), o sistema DEVE reautenticar uma vez e repetir só a página que falhou.
- SE a reautenticação falhar ou a página falhar de novo, ENTÃO o sistema DEVE levantar `ToolError` com o gate nomeado (SPEC-diagnostico-gate) e informar quantos itens já haviam sido coletados.
- O sistema DEVE aplicar um teto absoluto de 1000 itens por chamada (proteção contra consulta ilimitada).

### Sessão expirada com resposta 200 vazia ou HTML (issue #98)
- QUANDO uma leitura (GET) que deveria devolver JSON receber 200 com corpo vazio ou com corpo que não é JSON (por exemplo `text/html` da página de login), o sistema DEVE reautenticar uma vez e repetir a leitura, como faz para 401.
- SE a segunda resposta continuar vazia ou não for JSON, ENTÃO o sistema DEVE levantar `ToolError` com o diagnóstico do gate (SPEC-diagnostico-gate) dizendo que a sessão não foi restabelecida, sem repetir mais.
- O sistema NÃO DEVE reenviar POST, PUT ou DELETE por causa de resposta 200 vazia ou HTML (a escrita pode já ter sido processada); a regra vale só para GET.
- ONDE o corpo vazio for resposta válida do endpoint (204, ou 200 de uma tool que não espera JSON), o sistema NÃO DEVE reautenticar.
- O sistema NÃO DEVE reautenticar mais de uma vez por requisição, nem em laço, mesmo com respostas inválidas consecutivas.
- "Leitura que espera JSON" é um GET cujo cabeçalho `Accept` contém `application/json` (ou `application/rdf+json`); "corpo não-JSON" é todo corpo vazio, ou que não é interpretável como JSON, qualquer que seja o `content-type`.
- A mensagem do `ToolError` por sessão não restabelecida começa com `[sessao]` e diz que a sessão não foi restabelecida após o novo login.
- Na paginação, a leitura inválida de uma página repete só aquela página; as páginas já lidas não são lidas de novo.


## Gates
G3 (respx: 3 páginas, limite no meio da página, expiração na página 2, nextPage ausente, duplicata entre páginas, teto) → G4 → G5.
