# SPEC — log_time: lançar horas na Tabela de Horas (Time Tracking) do EWM

**Status:** DONE (G4; aceitação viva feita) · **Release:** v0.8.0 (Unreleased) · **RFC-mãe:** RFC-001 §5 · **Guarda-chuva:** `SPEC-ccm-interno` (destrava o `log_time` adiado) · **Depende de:** `SPEC-horas`
**Pesquisa:** G0 vivo (abaixo) · **Classe:** entregável de produto (escrita por serviço interno, com `dry_run` por padrão)

## Meta
Uma tool, `log_time(id, date, hours, time_code=None, comment=None, dry_run=True)`, que cria UMA entrada na Tabela de Horas de uma Tarefa para o usuário autenticado. É só o mecanismo do EWM. Regras de processo de uma organização (estado exigido, estimativa obrigatória, código de horas padrão) NÃO entram aqui: ficam na camada que chama a tool.

## Decisão de reuso
O desenho da escrita (serviço `workItem2` + `updateLinks` `addLink` do link `timeSheetEntry`, cabeçalho CSRF, leitura do `stateId` pela API Reportable, recusa de entrada idêntica) foi observado no `mcp-elm` de terceiros (MIT, autor autorizou o uso) e REIMPLEMENTADO aqui sobre o cliente e as convenções do elm-mcp. Nenhum trecho foi copiado. Diferenças medidas no G0: o nome do link não é enviado (o dela vinha localizado em pt-BR), os códigos de horas vêm do servidor (a tabela dela era fixa) e o `workType` vem do tipo do próprio item.

## Evidência G0 (aceitação viva em ambiente de teste, 22/dez/2026)
Feita numa project area de testes, em uma Tarefa descartável criada para isso (cancelada no fim). Nenhum identificador do tenant é registrado aqui.
1. **Códigos de horas vêm do servidor:** `GET …/service/com.ibm.team.workitem.common.internal.rest.IWorkItemRestService/timeCodes?projectAreaItemId=<PA>` (`Accept: text/json`) devolve `soapenv:Body.response.returnValue.values[]` com `{timeCodeId, timeCodeLabel}`. Sem a PA: HTTP 400 `No project area set`. O enumerado OSLC `…/oslc/enumerations/<PA>/timecode` responde 200 com lista vazia (não serve) e a API Reportable só expõe `timeCode`/`timeCodeId` como texto.
2. **Escrita:** `POST …/IWorkItemRestService/workItem2` (form-urlencoded) com `attributeIdentifiers=timeSpent`, `attributeValues=<total atual + novo, em ms>`, `itemId`, `type` (id do tipo, `task`), `stateId`, `updateLinks={"cmd":"addLink","type":"com.ibm.team.workitem.linktype.timeSheetEntry","end":"target","item":{…}}`, dois `additionalSaveParameters`, `sanitizeHTML=true`, `projectAreaItemId`. Cabeçalho `X-Jazz-CSRF-Prevent` = valor do cookie `JSESSIONID`.
3. **Nome do link:** não é necessário. Sem `name` o salvar funciona. (O `displayName` real do tipo de link no servidor é `Time Sheet Entry`.)
4. **`stateId`** não é o estado do workflow: é o UUID de versão do estado do item, lido da API Reportable (`workitem/workItem[id=N]/(itemId|stateId)`). `itemId` é o UUID que aparece na URI de `rtc_cm:timeSheet`. O id do tipo é o último segmento de `rtc_cm:type`; a PA vem de `oslc:serviceProvider` (`/contexts/<PA>/`).
5. **Data e duração:** a data vai como `AAAA-MM-DDT12:00:00.000Z` e volta idêntica em `rtc_cm:startDate`. A duração da entrada é `timeSpent` em milissegundos inteiros; o `rtc_cm:timeSpent` do item passa a ser a soma.
6. **`timeCode`:** o servidor aceita o RÓTULO. Enviar o id (`timecode.literal.*`) falha (`severity 4`, `Could not save work item`). Com o rótulo, a entrada grava `rtc_cm:timeCode` (rótulo) e `rtc_cm:timeCodeId` (id).
7. **Falha de regra vem com HTTP 200:** o corpo traz `OperationReportDTO` com `severity` ≥ 4 e `message`/`infos[].description`. Caso medido: `CRRTC1704E`, só o owner do item pode lançar horas.
8. **Leitura:** `list_time` e `get_hours` (com e sem `since`/`until`) enxergam o lançamento; `entries_read` e `total_hours` batem com o total do item.

## Tool
| Tool | Parâmetros | Retorno |
|---|---|---|
| `log_time` | `id`, `date` (`AAAA-MM-DD`), `hours` (número > 0 e ≤ 24), `time_code=None`, `comment=None`, `dry_run=True` | Com `dry_run=True`: `{"dry_run": true, "would_write": {…}}`. Com `dry_run=False`: `{"dry_run": false, "logged": true, "entry_uri", "verified", …}` |

Marcada como escrita (`readOnlyHint=false`).

## Critério de aceite (EARS)
- O sistema DEVE expor `log_time(id, date, hours, time_code=None, comment=None, dry_run=True)` com `dry_run=True` por padrão.
- QUANDO `dry_run=True`, o sistema DEVE validar tudo (entrada, tipo, owner, código de horas, duplicidade) e devolver o que gravaria (`would_write`), e NÃO DEVE enviar nenhuma requisição de escrita.
- QUANDO `dry_run=False` e todas as validações passarem, o sistema DEVE enviar UMA única requisição `workItem2` e DEVE reler a folha para confirmar a entrada nova, informando `verified`.
- SE `date` não for uma data `AAAA-MM-DD` válida, ou `hours` não for um número maior que 0 e até 24, ou `time_code`/`comment` não for texto, ENTÃO o sistema DEVE levantar `ToolError` antes de qualquer requisição.
- SE o tipo do work item não for `task`, ENTÃO o sistema DEVE levantar `ToolError` dizendo que o tipo não aceita horas por esta tool e qual é o tipo do item, e NÃO DEVE escrever.
- SE o owner do work item não for o usuário autenticado, ENTÃO o sistema DEVE levantar `ToolError` nomeando o owner e o usuário, e NÃO DEVE escrever. A tool NÃO DEVE aceitar parâmetro para lançar em nome de outra pessoa.
- QUANDO `time_code` for informado, o sistema DEVE validá-lo (rótulo ou id, sem diferenciar maiúsculas) contra os códigos que o servidor oferece para a project area e DEVE enviar o rótulo. SE não estiver na lista, ENTÃO DEVE levantar `ToolError` listando os códigos oferecidos.
- QUANDO `time_code` for omitido e o servidor oferecer exatamente um código, o sistema DEVE usá-lo. SE oferecer mais de um (ou nenhum), ENTÃO DEVE levantar `ToolError` listando os códigos, sem escolher um.
- SE já existir na folha uma entrada do mesmo usuário com o mesmo dia, a mesma duração e o mesmo código, ENTÃO o sistema DEVE recusar e informar a entrada existente, para que uma repetição não duplique.
- O sistema DEVE somar a nova duração ao `timeSpent` atual do item (em ms inteiros) e NÃO DEVE enviar o `name` do link.
- QUANDO `comment` for informado, o sistema DEVE enviá-lo como comentário do link da entrada.
- SE a resposta do salvar trouxer `severity` ≥ 4 (mesmo com HTTP 200), ENTÃO o sistema DEVE levantar `ToolError` com a mensagem do servidor (limitada a 300 caracteres).
- SE a sessão estiver expirada durante o salvar, ENTÃO o sistema DEVE levantar `ToolError` orientando a repetir a chamada (a verificação de duplicidade impede lançamento duplo) e NÃO DEVE reenviar o salvar sozinho.
- O sistema DEVE manter mesma origem (`assert_same_origin`) e o diagnóstico de gate já existentes, e NÃO DEVE registrar cookies ou senha.
- O sistema NÃO DEVE conter regra de processo de organização (estado exigido, estimativa obrigatória, código padrão por política).

## Fora de escopo
Remover ou alterar entrada (`remove_time`), lançar em outro usuário, tipos que não sejam `task`, ajuste do total sem entrada, leitura de horas (já em `SPEC-horas`).

## Riscos
Serviço interno do EWM (`internal.rest`): sem suporte da IBM, pode mudar entre versões. Mitigação: `dry_run=True` por padrão, uma tentativa, releitura de confirmação, falha explícita com a mensagem do servidor.

## Gates
G0 vivo (feito) → G3 (respx: dry_run sem escrita; escrita feliz com corpo exato; tipo errado; owner errado; código inválido, omitido com 1 e com 2; duplicado; severity 4 com HTTP 200; sessão expirada; entradas inválidas; contrato) → G4 → aceitação viva com a própria tool (abaixo).

## Aceitação viva com a tool (22/dez/2026)
Num item `task` descartável (owner = usuário autenticado), com 2 entradas já lançadas no G0 (uma de 0,5 h e uma de 1 h).
1. `log_time(...)` sem `dry_run`: devolveu `dry_run: true` e `would_write` com o rótulo do código resolvido e o total do item após a entrada; nenhuma entrada nova na folha.
2. Sem `time_code` com 2 códigos oferecidos: recusado, listando os 2 códigos. Com código inexistente: recusado, listando os oferecidos.
3. Entrada idêntica à já lançada no G0: recusada, com a URI da entrada existente.
4. `log_time(..., dry_run=False)` com `comment`: uma entrada nova (0,25 h), `logged: true`, `verified: true`, `entry_uri` informado. `list_time` passou a listar 3 entradas e `get_hours` (`group_by="item"`) somou 1,75 h, igual ao total do item. A leitura do item pelo serviço interno mostrou o `comment` no link da entrada, e a API Reportable mostrou `workType` igual ao tipo do item.
5. Item de outro tipo (um item de backlog): recusado antes de qualquer escrita, nomeando o tipo.
6. Total de lançamentos reais da aceitação viva (G0 + tool): 3. O item de teste foi cancelado ao final.
