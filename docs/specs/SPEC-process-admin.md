# SPEC — Administração de processo do CCM: equipes, membros, funções, categorias e ações por item

**Status:** IMPLEMENTED (G4; aceitação viva feita) · **Release:** próxima (Unreleased), atrás de opt-in · **RFC-mãe:** RFC-001 §5 · **Guarda-chuva:** `SPEC-ccm-interno` (categorias e ações por item usam serviço interno) · **Depende de:** `SPEC-ccm-times` (`list_teams`), `SPEC-read-only-mode`
**Pesquisa:** G0 vivo (abaixo) · **Classe:** entregável de produto (escrita de configuração compartilhada, desligada por padrão)

## Meta
Dar ao líder de uma project area do CCM (EWM) as operações de administração de processo que hoje só existem na tela web: criar e renomear equipe (área de time), incluir e remover membro, definir as funções de um membro, criar categoria de item de trabalho e associar equipe a categoria. E dar a qualquer usuário uma leitura que falta: as ações de workflow válidas para UM item no estado atual dele (`list_workflow` é por tipo e lista todas).

Essas escritas mudam a configuração do time inteiro (quem é membro, que permissões tem, para qual equipe um item vai). Um erro afeta todos os membros da project area. Por isso as tools de escrita deste lote só existem quando o operador do servidor liga `ELM_ENABLE_ADMIN=1`, e mostram o que fariam (`dry_run=True`) até receberem `dry_run=False`.

## Decisão de reuso
O desenho de categorias (serviço `workItemCategories`, uma equipe por linha de desenvolvimento) e de ações válidas por item (`getWorkItemEditableProperties`) foi observado no `mcp-elm` de terceiros (MIT, autora autorizou o uso) e REIMPLEMENTADO aqui sobre o cliente e as convenções do elm-mcp. Nenhum trecho foi copiado. Diferenças medidas no G0:
- Equipes, membros e funções usam o **Process REST documentado** (`/ccm/process/...`), o mesmo de `list_teams`, e não o serviço interno `IProcessWebUIService` que o outro servidor usa.
- Sem conferência de "Líder do Time" no cliente: o nome da função varia por processo (é dado do tenant). Quem decide a permissão é o servidor, e a recusa dele chega pelo diagnóstico de gate existente.
- Sem função padrão ao incluir membro (no outro servidor era um rótulo do processo de uma organização): sem `roles`, o membro entra só com a função implícita do processo.
- Sem token de confirmação: segue o padrão do repo (`log_time`): `dry_run=True` por padrão, uma tentativa, releitura.

## Evidência G0 (ambiente de teste, 22/dez/2026)
Feita numa project area de testes, com uma equipe e uma categoria descartáveis, membro = o próprio usuário autenticado. Nenhum identificador do tenant é registrado aqui.

**Process REST (documentado):**
1. `GET /ccm/process/project-areas/{pa}/team-areas` lista as equipes (o que `list_teams` já usa). `GET .../team-areas/{ta}` traz nome, `summary`, `description`, `archived`. O documento NÃO traz a equipe-mãe (só `children`).
2. **Criar:** `POST .../project-areas/{pa}/team-areas` com `Content-Type: application/xml` e corpo `<jp06:team-area jp06:name="…"><jp06:summary/><jp06:description/><jp06:parent-url>{url da PA ou da equipe-mãe}</jp06:parent-url></jp06:team-area>` → `201` com `Location` da equipe nova. Sem `parent-url`: `400 Parent URL was empty.` (o nome `parent-area-url` dá o mesmo 400).
3. **Renomear:** `PUT .../team-areas/{ta}` com o mesmo documento (nome novo, `summary` e `description` atuais) → `200`; a releitura mostra o nome novo.
4. **Incluir membro:** `POST .../team-areas/{ta}/members` com raiz `<jp06:members><jp06:member><jp06:user-url>{/jts/users/{id}}</jp06:user-url><jp06:role-assignments><jp06:role-assignment><jp06:role-url>…</jp06:role-url>…` → `201` com `Location` `.../members/{id}`. Com raiz `<jp06:member>` o servidor responde `200` e NÃO inclui ninguém (por isso a releitura é obrigatória). `PUT .../members` → `405`.
5. **Funções:** `POST .../members/{id}/role-assignments` com `<jp06:role-assignments>…` acrescenta (`201`); `DELETE .../members/{id}/role-assignments/{função}` remove (`200`). `PUT` também acrescenta (não substitui). Funções que o usuário tem na área-mãe (na PA) aparecem na leitura do membro da equipe e o `DELETE` delas responde `200` sem efeito: são herdadas.
6. **Remover membro:** `DELETE .../team-areas/{ta}/members/{id}` → `200`; a leitura do membro passa a `404`. Observado: ao incluir o mesmo usuário de novo, funções que ele tinha antes voltam.
7. **Usuário:** `GET /jts/users/{id}` com `Accept: application/rdf+xml` → `200`; usuário inexistente → `404`.
8. **Funções do processo:** `GET .../team-areas/{ta}/roles` lista `{url, id, label}`.

**Serviço interno (sem alternativa documentada), `IWorkItemRestService`:**
9. **Categorias:** `GET …/workItemCategories?projectAreaItemId={pa}` (`Accept: text/json`) devolve `{itemId, name, categoryId ("/Raiz/Filha/"), description, isArchived, associatedTeamAreas[], defaultTeamArea}`. A categoria raiz tem nome localizado (o caminho de um segmento só); a tool a descobre pela forma, nunca pelo nome. Gravar: `POST …/workItemCategories` (form-urlencoded) com `projectAreaItemId` e `categories=[{…, "isModified": true}]`; categoria nova com `itemId "0"`. Cabeçalho `X-Jazz-CSRF-Prevent` = cookie `JSESSIONID`.
10. **Linha de desenvolvimento de cada equipe:** `GET …/workItemTeamAreas?projectAreaItemId={pa}` devolve `{itemId, timelineId}`. O EWM aceita uma equipe por linha numa categoria: associar uma equipe substitui a da mesma linha.
11. **Ações válidas por item:** `GET …/workItemDTO2?id={n}` dá o `itemId` interno; `POST …/getWorkItemEditableProperties` (form; consulta, não grava) com `itemId` e `projectAreaItemId` devolve o conjunto `actionValues` (`{id, label}`) válido no estado atual e `requiredProperties`; com `workflowActionId` os obrigatórios são os da ação. O OSLC não serve: os documentos de ação (`/oslc/workflows/.../actions/...`) só trazem `rdf:about` em JSON e só o estado-resultado em XML, nunca o estado de origem.

## Tools
| Tool | Registro | Parâmetros | Escreve |
|---|---|---|---|
| `list_workitem_actions` | sempre | `id` | não |
| `create_team_area` | só com `ELM_ENABLE_ADMIN` | `project`, `name`, `parent_team=None`, `description=None`, `dry_run=True` | Process REST |
| `rename_team_area` | só com `ELM_ENABLE_ADMIN` | `project`, `team`, `new_name`, `dry_run=True` | Process REST |
| `add_team_member` | só com `ELM_ENABLE_ADMIN` | `project`, `team`, `user`, `roles=None`, `dry_run=True` | Process REST |
| `set_member_roles` | só com `ELM_ENABLE_ADMIN` | `project`, `team`, `user`, `roles`, `dry_run=True` | Process REST |
| `remove_team_member` | só com `ELM_ENABLE_ADMIN` | `project`, `team`, `user`, `dry_run=True` | Process REST |
| `create_category` | só com `ELM_ENABLE_ADMIN` | `project`, `name`, `team`, `parent_category=None`, `description=None`, `dry_run=True` | serviço interno |
| `assign_team_to_category` | só com `ELM_ENABLE_ADMIN` | `project`, `category`, `team`, `dry_run=True` | serviço interno |

`team` = nome (sem diferenciar maiúsculas) ou id de uma equipe ativa. `user` = id do usuário (o último segmento de `/jts/users/{id}`). `roles` = ids ou rótulos das funções do processo. `category` = caminho (`/Raiz/Filha/`, ou sem a raiz), id ou nome único.

## Critério de aceite (EARS)
**Registro**
- O sistema DEVE ler `ELM_ENABLE_ADMIN` na partida; `1`, `true` e `yes` (sem diferenciar maiúsculas, ignorando espaços) ligam o lote.
- SE `ELM_ENABLE_ADMIN` estiver ausente ou com outro valor, ENTÃO o sistema NÃO DEVE registrar nenhuma tool de escrita deste lote.
- ENQUANTO `ELM_READ_ONLY` estiver ligado, o sistema NÃO DEVE registrar nenhuma tool de escrita deste lote, mesmo com `ELM_ENABLE_ADMIN` ligado.
- O sistema DEVE registrar `list_workitem_actions` sempre, como somente leitura.
- O contrato congelado padrão (`tests/contract/tools.snapshot.json`) DEVE descrever o servidor sem o lote; o contrato das tools do lote DEVE ficar em `tests/contract/tools.admin.snapshot.json`, gerado pelo mesmo `scripts/update_contract.py`.

**Comportamento comum das escritas**
- O sistema DEVE ter `dry_run=True` por padrão em toda tool de escrita deste lote.
- QUANDO `dry_run=True`, o sistema DEVE ler o estado, validar tudo e devolver `{"dry_run": true, "would_write": {...}, "warning": ...}`, e NÃO DEVE enviar nenhuma requisição de escrita.
- O sistema DEVE dizer, no `warning` do resultado e na descrição de cada tool, que a operação muda a configuração do time inteiro (todos os membros da project area).
- QUANDO `dry_run=False`, o sistema DEVE enviar a escrita uma vez, sem reenvio automático de POST, e DEVE reler o recurso para confirmar, devolvendo `verified`.
- SE o servidor recusar (403, 4xx, falha com HTTP 200), ENTÃO o sistema DEVE levantar `ToolError` com o diagnóstico de gate existente.
- O sistema DEVE descobrir a project area, as equipes, as funções e as categorias pelo servidor, e NÃO DEVE conter nome de função, de categoria raiz ou de processo de organização (a única exceção é a função implícita `default` do próprio Jazz, que nunca é atribuída nem removida).

**Equipes e membros (Process REST)**
- QUANDO `create_team_area` for chamada, o sistema DEVE recusar nome vazio, com `/`, ou igual (sem diferenciar maiúsculas) ao de outra equipe da project area, e DEVE criar a equipe sob a PA ou sob `parent_team`.
- QUANDO `rename_team_area` for chamada, o sistema DEVE preservar `summary` e `description` e recusar nome vazio, igual ao atual ou já usado por outra equipe.
- SE `team` não corresponder a exatamente uma equipe ativa, ENTÃO o sistema DEVE levantar `ToolError` listando as equipes ativas.
- QUANDO `add_team_member` for chamada, o sistema DEVE conferir que o usuário existe e ainda não é membro da equipe, e DEVE resolver `roles` contra as funções da equipe; SE uma função não existir, ENTÃO DEVE recusar listando as disponíveis.
- QUANDO `set_member_roles` for chamada, o sistema DEVE acrescentar as funções que faltam e remover as que sobram, e DEVE informar `inherited` com as funções que continuam porque vêm de uma área-mãe.
- QUANDO `remove_team_member` for chamada, o sistema DEVE recusar se o usuário não for membro, e DEVE avisar quando o usuário for o próprio autenticado.

**Categorias (serviço interno)**
- QUANDO `create_category` for chamada, o sistema DEVE criar a categoria sob `parent_category` ou sob a raiz descoberta, com a equipe como associada e padrão, e DEVE recusar nome vazio, com `/` ou caminho já existente.
- SE a project area tiver mais de uma categoria de um segmento e `parent_category` não for informada, ENTÃO o sistema DEVE recusar pedindo `parent_category`.
- QUANDO `assign_team_to_category` for chamada, o sistema DEVE substituir a equipe da mesma linha de desenvolvimento, manter as de outras linhas, e DEVE mostrar em `would_write` as equipes que saem.
- SE a equipe já estiver associada à categoria, ENTÃO o sistema DEVE recusar sem escrever.

**Ações por item**
- QUANDO `list_workitem_actions(id)` for chamada, o sistema DEVE devolver o estado atual do item e as ações válidas nele (`id`, `title`) e, para cada ação, os campos obrigatórios que o servidor informar (`required_fields`).
- SE o servidor não devolver a lista de ações válidas, ENTÃO o sistema DEVE levantar `ToolError`, e NÃO DEVE cair para a lista do tipo inteiro.

## Fora de escopo
Arquivar ou excluir equipe e categoria, administradores da área (`admins`), iterações e linhas de desenvolvimento, equipes do RM, conferência de autoridade no cliente, token de confirmação.

## Riscos
- Configuração compartilhada: um erro afeta a project area inteira. Mitigação: opt-in, `dry_run=True`, releitura, aviso no resultado.
- Serviço interno (categorias, ações por item): sem suporte da IBM, pode mudar entre versões. Mitigação: uma tentativa, releitura, falha explícita.

## Gates
G0 vivo (feito) → G3 (respx: registro por variável; dry_run sem escrita; corpo exato de cada escrita; recusas; substituição na categoria; ações válidas com obrigatórios) → G4 → aceitação viva com as tools (abaixo).

## Aceitação viva com as tools (22/dez/2026)
Na project area de testes, com o lote ligado (`ELM_ENABLE_ADMIN=1`), uma equipe descartável e uma categoria descartável, ambas com nome marcado como teste. Resultado registrado em `## Resultado da aceitação viva`, abaixo.

## Resultado da aceitação viva
Executada pelas próprias tools (`server.<tool>` com `ELM_ENABLE_ADMIN=1`), usuário de teste = o autenticado.
1. **Leitura:** `list_workitem_actions` num item fechado devolveu o estado atual (título e id) e só as 2 ações que partem dele (o tipo tem 14), cada uma com seus `required_fields`; os obrigatórios diferem entre as ações. `list_teams` viu a equipe de teste.
2. **Dry run (nada gravado):** `create_team_area` devolveu `would_write` e `warning`; nome já usado foi recusado; `add_team_member` de quem já é membro foi recusado indicando `set_member_roles`; função inexistente foi recusada listando as do processo; usuário inexistente foi recusado; `remove_team_member` de si mesmo trouxe o aviso; `create_category` mostrou o caminho sob a raiz descoberta (de nome localizado); `assign_team_to_category` mostrou `teams_leaving`.
3. **Escritas reais, todas `verified: true`:** `rename_team_area`; `set_member_roles` (acrescentou 1 função; a função que o usuário tem na PA voltou em `inherited`); `remove_team_member`; `add_team_member` com 1 função (uma função que ele tinha antes da remoção voltou junto, como no G0 item 6); `create_category` (equipe de teste associada e padrão); `assign_team_to_category` da categoria de teste para outra equipe da mesma linha (a de teste saiu). Repetir a associação foi recusado sem escrever.
4. **`create_team_area` com `dry_run=False` NÃO foi exercida pela tool:** o limite do teste era uma equipe, e ela já tinha sido criada no G0 (item 2) pelo mesmo POST que a tool envia. O corpo exato está coberto pelo G3.
5. **Limpeza:** a categoria de teste foi arquivada (`isArchived: true` pelo mesmo serviço), o usuário saiu da equipe de teste e a equipe foi arquivada (`PUT` com `<jp06:archived>true</jp06:archived>`, `200`; o Process REST não aceita `DELETE` de equipe: `405`). Ficaram no servidor, arquivadas: 1 equipe e 1 categoria de teste. A categoria e a equipe reais da PA não foram tocadas.

Achado da aceitação: o servidor lista a função implícita `default` entre as funções da equipe; `set_member_roles` nunca a remove (é do Jazz, não de um processo).
