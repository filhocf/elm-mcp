# SPEC — Relatórios (Report Builder / RS) via REST

**Status:** IMPLEMENTED (G0 e aceitação viva feitos em 22/dez/2026; PR pendente) · **Release:** v0.8.0 · **RFC-mãe:** RFC-001 §6
**Classe:** entregável de produto — pedido do time de gestão

## Meta
Expor para agentes e gestão os **relatórios já montados no Report Builder**, sem tocar o banco do ALM.

## Evidência (servidor de referência, Report Builder 7.0.1 SR1, medida em 22/dez/2026 com conta de líder)
- **Autenticação:** o login por formulário do JTS (`POST /jts/j_security_check`) cria a sessão que vale para `/rs`, mas uma chamada
  `/rs/*` pode responder 401 com o header `x-jazz-web-oauth-url`. Seguir essa URL com a sessão JTS completa o OAuth "web" do Jazz
  (302/307 até a página do Report Builder) e a chamada repetida passa. Em sessões já associadas o 401 não ocorreu; o fluxo fica
  implementado e testado. Basic auth: 401.
- **Listagem existe:** `GET /rs/reportdefinition` com `Accept: application/json` devolve um `ReportDefinitionList` (JSON-LD, ~3 mil
  definições, chave `memberReportDefinition`). **Só traz URLs**: sem título, criador ou visibilidade. Parâmetros de página/filtro
  (`limit`, `offset`, `title`, `inline`, `expand`, `pageSize`) são ignorados. `rdf+xml` e `turtle` trazem o mesmo conteúdo.
- **Definição:** `GET /rs/reportdefinition/{id}` (JSON) devolve `@graph`: o nó `ReportDefinition` (`identifier`, `title`, `creator`,
  `visibility`, `modified`, `reportVisualizationKind` (string ou lista), `reportQuery`) e os nós `ReportQueryDataItem` (colunas, com
  `dataItemPosition`, `reportQueryDisplayValueVariable`, `title`, `dataItemType`; coluna agregada não tem variável) e `ReportParameter`.
  A definição de relatório privado de outro usuário é legível; a execução dele é 403.
- **Execução:** `GET /rs/query/{queryId}/dataservice?report={reportId}&limit=N&basicAuthenticationEnabled=true` devolve XML `<results>` com
  um `<result>` por linha. **`queryId` ≠ `reportId`**: o id da consulta vem de `reportQuery` na definição (o 404 com o mesmo id nos dois
  vinha daí). O `limit` é respeitado. Nome de coluna = nome do elemento filho.
- **Erros:** definição inexistente 404; execução de relatório privado de outro usuário 403; `/rs/application-about` existe (200) no servidor de referência.
- **Custo:** execuções passaram de 120 s em relatórios grandes; a de aceitação (limit 5) levou menos de 1 s.

## Escopo (implementado)
- `list_reports(query=None, limit=50)`: lê a lista (1 chamada) e a definição de cada candidato (1 GET por definição, 4 em paralelo),
  mais novos primeiro. Sem `query`, lê só as `limit` primeiras; com `query` (texto no título, sem diferenciar maiúsculas), lê até
  `limit` acertos ou 400 definições. Devolve `{items, total, scanned, truncated}`.
- `get_report(id)`: definição resumida (título, descrição, criador, visibilidade, visualização, colunas, parâmetros).
- `run_report(id, limit=100, timeout=300)`: resolve o `queryId` pela definição, executa pelo dataservice pedindo `limit`+1 linhas
  (detecta corte) e devolve `{columns, rows, truncated}`. Roda com os valores padrão salvos no relatório.
- OAuth do RS em `reports.py` (`_rs_get`): 401 com `x-jazz-web-oauth-url` → segue a URL (mesma origem) e repete a chamada uma vez.
- Somente leitura (`readOnlyHint`). Sem configuração de relatórios no perfil: a listagem existe no servidor.

## Restrições (não negociáveis)
- O sistema NÃO DEVE acessar o banco transacional do Jazz.
- O sistema NÃO DEVE varrer ids de relatório por tentativa: só lê definições que a lista do servidor informa, com teto (400) por chamada.
- Ordem de fonte: Report Builder (dataservice) → Reportable REST da aplicação → LQE/SPARQL → Data Warehouse (fallback).

## Critério de aceite (EARS)
- QUANDO uma chamada ao RS receber 401 com `x-jazz-web-oauth-url`, o sistema DEVE completar o OAuth do Jazz e repetir a chamada uma única vez.
- QUANDO `list_reports` for chamado, o sistema DEVE retornar no máximo `limit` itens com id, título, criador, visibilidade e data de modificação, e `truncated` verdadeiro se houver definições não lidas.
- QUANDO `list_reports` receber `query`, o sistema DEVE devolver só definições cujo título contém o texto, sem diferenciar maiúsculas.
- QUANDO `run_report` for chamado com id válido, o sistema DEVE retornar no máximo `limit` linhas, com nomes de coluna, e `truncated` verdadeiro se o relatório tiver mais.
- O sistema DEVE aplicar timeout configurável e, SE estourar, ENTÃO DEVE levantar `ToolError` dizendo que o relatório é pesado e sugerindo `limit` menor.
- SE o Report Builder não estiver instalado (404 em `/rs/application-about`), ENTÃO o sistema DEVE sinalizar com `ToolError` claro.
- SE o id não for numérico, ENTÃO o sistema DEVE recusar antes de qualquer chamada.

## Aceitação viva (22/dez/2026, servidor de referência, conta de líder, somente leitura)
- `list_reports(limit=5)`: 5 itens de 3052, 6,8 s, `truncated=true`.
- `list_reports(query=..., limit=3)`: 400 definições inspecionadas em ~21 s (teto), `truncated=true`. Motivo do teto: a lista não traz títulos.
- `get_report` de 1 relatório público: título, visualização, 9 colunas (1 agregada sem nome) e 7 parâmetros.
- `run_report` do mesmo relatório com `limit=5`: 8 colunas, 5 linhas, `truncated=true`, 0,5 s.
- `run_report` de relatório privado de outro usuário: `ToolError` com o 403 diagnosticado. `get_report` de id inexistente: `ToolError` 404.
- Limite conhecido: sem um filtro no servidor, achar um relatório por título custa até 400 leituras; usar `get_report`/`run_report` direto quando o id é conhecido.

## Gates
G0 feito → G3 (testes com respostas gravadas em `tests/fixtures/rs_*`: OAuth 401, lista, definição, dataservice, timeout, RS ausente, id inválido) → G4 → G5 → aceitação viva (acima).
