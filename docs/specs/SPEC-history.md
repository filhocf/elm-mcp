# SPEC — Histórico de alterações (work item e requisito), só leitura

**Status:** DONE (G4; aceitação viva só de leitura) · **Release:** v0.9.0 (Unreleased) · **RFC-mãe:** RFC-001 §5 · **Guarda-chuva:** `SPEC-ccm-interno`, `SPEC-rm-consulta`
**Pesquisa:** G0 vivo (abaixo) · **Classe:** entregável de produto (leitura pela API de relatório, sem escrita)

## Meta
Responder "quem mudou o quê e quando" sem abrir a tela do ALM. Duas tools de leitura: `get_workitem_history(id, limit=50)` e `get_requirement_history(uri, limit=50)`. Ambas devolvem uma lista PLANA de mudanças, da mais recente para a mais antiga.

## Decisão de reuso
O desenho (EWM: `itemHistory` da API Reportable; DOORS Next: `publish/resources?history=true`) foi observado no `mcp-elm` de terceiros (MIT, autor autorizou o uso) e REIMPLEMENTADO aqui sobre o cliente e as convenções do elm-mcp. Nenhum trecho foi copiado. Diferença: lá o EWM devolvia snapshots crus e uma lista de transições de estado; aqui o servidor devolve só as mudanças por campo (de, para, data, autor).

## Evidência G0 (aceitação viva, 22/dez/2026, somente GET)
Feita em uma project area de testes e em um requisito real de outra project area, só para leitura. Nenhum identificador do tenant é registrado aqui.
1. **EWM:** `GET …/ccm/rpt/repository/workitem?fields=workitem/workItem[id=N]/(id|itemHistory/(<campos>))` (`Accept: application/xml`) devolve UM `itemHistory` por versão salva, da mais nova para a mais antiga, com `modified`, `modifiedBy/(userId|name)` e o estado completo da versão. Com o curinga `(*)` as referências (`state`, `owner`, `type`…) vêm vazias: é preciso pedir `state/(id|name)`, `owner/(userId|name)`, `type/(id|name)`, `priority/(id|name)`, `severity/(id|name)`, `target/(id|name)` (Planned For) e `category/(id|name)` (Filed Against) de forma explícita. O servidor não guarda "campo X mudou": a mudança sai da comparação de duas versões vizinhas.
2. **Paginação EWM:** a página conta itens (não versões). Um item com 26 versões veio inteiro na primeira página; o `rel="next"` da resposta levou a uma página vazia (`<workitem Version="1.0.0"></workitem>`). A tool faz UMA requisição.
3. **Item inexistente no EWM:** a resposta é 200 sem `workItem`; a tool trata como "não encontrado".
4. **DOORS Next, histórico:** `GET …/rm/publish/resources?resourceURI=<uri>&history=true` (`Accept: application/xml`) devolve `ds:dataSource/ds:artifact/ds:aggregatedContent/history:history` com um `history:changeLog` por gravação (autor em `rrm:creator/rrm:title`, data em `rrm:modified`) e `history:changeEntry` (`changeEvent`, `eventType`, `rrm:title` = campo, `history:oldValue` e `history:value`). Atributos simples trazem valor anterior e novo. Texto rico (ex.: o texto principal) traz só a URL `…?revision=<id>`, isto é, o id da revisão anterior e da nova. Funciona sem configuração (stream) e sem baseline. Os eventos `OBJECT_TYPE`, `FOLDER` e `TEAM_OWNERSHIP` usam o próprio nome técnico como título.
5. **Recurso que não é artefato:** uma pasta responde 200 com `rrm:totalCount="0"`. Uma URI inexistente responde 400.
6. **Limite medido:** em artefatos de módulo (prefixo `WR_`) a mesma chamada não respondeu em mais de 240 s (leitura expirou, duas vezes). A tool traduz a expiração em erro claro em vez de deixar a exceção do transporte vazar.
7. **Conteúdo de uma revisão antiga NÃO é exposto de forma documentada.** `GET <uri>?revision=<id>` com `OSLC-Core-Version: 2.0` (RDF ou JSON) responde 200 com o conteúdo da revisão ATUAL para qualquer id (a `ETag` traz sempre o id da atual); `publish/resources?resourceURI=<uri>?revision=<id>` também devolve o mesmo corpo para ids diferentes. A tela web obtém a revisão por um serviço interno (cabeçalho `DoorsRP-Request-Type: private`), não documentado. Por isso `get_requirement_revision` NÃO foi implementada: ficaria presa a um serviço interno e sem contrato.

## Tools
| Tool | Parâmetros | Retorno |
|---|---|---|
| `get_workitem_history` | `id`, `limit=50` (1 a 500) | `{"id", "versions", "changes": [{"date", "author", "field", "from", "to"}], "truncated"}` |
| `get_requirement_history` | `uri`, `limit=50` (1 a 500) | `{"uri", "id", "title", "type", "changes": [{"date", "author", "field", "action", "from", "to", "rich_text"?}], "truncated"}` |

Ambas marcadas como leitura (`readOnlyHint=true`). Campos comparados no work item: `summary`, `description`, `state`, `owner`, `type`, `priority`, `severity`, `planned_for`, `filed_against`, `due_date`, `tags`. `from`/`to` são texto (nome da pessoa, do estado…), `null` quando vazio; textos acima de 500 caracteres são cortados com `…`. No requisito, `rich_text: true` indica que `from`/`to` são ids de revisão.

## Critério de aceite (EARS)
- O sistema DEVE expor `get_workitem_history(id, limit=50)` e `get_requirement_history(uri, limit=50)` como tools de leitura e NÃO DEVE enviar nenhuma requisição que não seja GET.
- QUANDO `get_workitem_history` for chamada, o sistema DEVE enviar UMA requisição à API Reportable e DEVE comparar cada versão com a anterior, devolvendo uma linha por campo alterado, com data e autor da versão que alterou, da mais recente para a mais antiga.
- O sistema DEVE tratar a primeira versão do work item como criação e NÃO DEVE listá-la como mudança.
- SE `id` não for numérico, ENTÃO o sistema DEVE levantar `ToolError` antes de qualquer requisição.
- SE o EWM não devolver nenhuma versão do item, ENTÃO o sistema DEVE levantar `ToolError` dizendo que o item não foi encontrado.
- SE `limit` não for um inteiro de 1 a 500, ENTÃO o sistema DEVE levantar `ToolError` antes de qualquer requisição.
- QUANDO houver mais mudanças que `limit`, o sistema DEVE devolver só as `limit` mais recentes e `truncated: true`.
- QUANDO `get_requirement_history` for chamada, o sistema DEVE ler `publish/resources?history=true` do próprio servidor e DEVE devolver uma linha por `changeEntry`, com data e autor do `changeLog`, da mais recente para a mais antiga.
- QUANDO o valor de uma entrada for uma URL com `?revision=<id>`, o sistema DEVE devolver o id da revisão em `from`/`to` e `rich_text: true`.
- SE `uri` não estiver no servidor configurado e sob `/rm/`, ENTÃO o sistema DEVE levantar `ToolError` antes de qualquer requisição.
- SE a resposta não trouxer artefato (`totalCount` 0), ENTÃO o sistema DEVE levantar `ToolError` dizendo que o recurso não é um artefato com histórico.
- SE a leitura do histórico expirar, ENTÃO o sistema DEVE levantar `ToolError` explicando que o servidor não respondeu a tempo (ex.: artefatos de módulo).
- O sistema NÃO DEVE expor `get_requirement_revision`, pois o conteúdo de uma revisão antiga só existe em serviço interno (evidência 7).
