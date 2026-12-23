# SPEC — Escrita de iterações e liberações do CCM (lote admin, opt-in)

**Status:** IMPLEMENTED (G3/G4; aceitação viva parcial, ver "Pendências") · **Release:** próxima (Unreleased), atrás de opt-in · **RFC-mãe:** RFC-001 §5 · **Guarda-chuva:** `SPEC-ccm-interno` (só há serviço interno) · **Depende de:** `SPEC-iteracoes-project-area` (`list_iterations`), `SPEC-read-only-mode`, mecanismo `ELM_ENABLE_ADMIN` de `SPEC-process-admin`
**Pesquisa:** G0 vivo numa project area de testes (abaixo) · **Classe:** entregável de produto (escrita de configuração compartilhada, desligada por padrão)

## Meta
Dar ao líder de uma project area do CCM (EWM) o que hoje só existe no editor web da project area: criar e alterar iterações (sprints, entregas: nome, datas, pai, arquivar) e criar, alterar e listar liberações (releases/deliverables, os valores do campo "Encontrado em" do item). Iterações e liberações são compartilhadas por todos os membros e todos os planos da project area, por isso as escritas ficam no lote admin: só existem com `ELM_ENABLE_ADMIN=1` e mostram o que fariam (`dry_run=True`) até receberem `dry_run=False`. A listagem de liberações é leitura e é sempre registrada.

## Lote admin: só serviço interno
O Process REST documentado (`/ccm/process/project-areas/{pa}/timelines`, `.../timelines/{tl}/iterations`, `.../iterations/{it}/children`) só LÊ linhas do tempo e iterações: `POST` e `PUT` em todos esses recursos respondem `405`, e `OPTIONS` responde `501`. Não há API documentada para liberações. As escritas usam os serviços internos do editor web, sem suporte da IBM e sujeitos a mudar entre versões. Por isso estas tools ficam no lote admin.

## Evidência G0 (ambiente de teste, 23/dez/2026)
Feita numa project area de testes, com nomes prefixados por um marcador de teste. Nenhum identificador do tenant é registrado aqui.

**Leitura (`IProcessWebUIService`, `Accept: text/json`, resposta SOAP em JSON):**
1. `GET …/projectDevelopmentLines?uuid={pa}&includeArchived=true&processAreaContext=1` → linhas do tempo `{itemId, stateId, id, label, projectTimeline, archived}`.
2. `GET …/iterations?uuid={timeline}&includeArchived=true` → árvore `{itemId, stateId, id, label, parentItemId, startDate, endDate, archived, hasDeliverable, iterations[]}`. O tipo da iteração NÃO vem nesta leitura nem no documento OSLC (`/ccm/oslc/iterations/{itemId}`, que traz título, datas, `archived`, `hasDeliverable` e linha do tempo).
3. `GET …/iterationTypes?processAreaItemId={pa}&processAreaContext=1` → tipos `{itemId, id, label}` do processo.
4. `GET …IProcessWebUIServiceWithChecks/projectAreaByUUIDWithLimitedMembersWithChecks?processAreaItemId={pa}&maxMembers=1&checkProcessAuthoringLicenses=false` → propriedades da project area: `stateId`, `locale`, `publicVisible`, `memberVisible`, `specificUserVisible`, `processProviderDTO.itemId`.

**Escrita de iterações:** `POST …IProcessWebUIService/projectArea` (form-urlencoded; `X-Jazz-CSRF-Prevent` = cookie `JSESSIONID`) é o "Salvar" do editor. Campos: `itemId` (pa), `stateId` (da pa, trava otimista), `owningApplicationKey=JTS-Sentinel-Id`, `jsonMembers={}`, `jsonAdmins={}`, `processLocale`, um `jsonIterations` por iteração alterada, `publicVisible`, `memberVisible`, `specificUserVisible`, `internalProcessProviderUUID`. Objeto da iteração: `{itemId, stateId, timelineItemId, timelineStateId, parentItemId, parentStateId, iterationTypeItemId, id, contextId, originalContextId, name, hasDeliverable, archived, startDate, endDate, current, iterations[]}`; `contextId` = id da linha do tempo e ids das iterações do caminho, separados por `~#_~#`.
5. **Criar:** objeto com `itemId "new0"` e `stateId "new"`; basta ele (o pai não precisa ir junto), no topo da linha do tempo ou sob uma iteração → `200`, a releitura mostra a iteração nova.
6. **Alterar nome, datas, arquivar:** o objeto da iteração com os campos novos → `200`; a releitura mostra a mudança. `archived=true` arquiva (a UI esconde; continua na leitura com `includeArchived`).
7. **Mover (trocar o pai):** mandar só o filho com o pai novo deixa o filho listado sob os DOIS pais. Mandar o pai antigo (sem o filho), o pai novo (com o filho) e o filho → `200`, o filho fica só sob o pai novo.
8. **`stateId` velho da project area** → `409` `StaleDataException` (CRJAZ6057E); nada é gravado.
9. **Tipo da iteração:** a UI manda `iterationTypeItemId` do tipo escolhido; gravar de novo a iteração com o tipo "nenhum" apagou o tipo escolhido antes. Como nenhuma leitura informa o tipo, regravar uma iteração sem saber o tipo pode apagá-lo.
10. **Incidente:** um teste que omitiu `publicVisible`, `memberVisible` e `specificUserVisible` (e o provedor de processo) foi aceito (`200`) e, em seguida, o usuário de teste perdeu toda leitura da project area (403 em leitura, OSLC e editor; a project area sumiu da lista). O salvar do editor grava TODAS as propriedades da project area que recebe; campo ausente vira o padrão do servidor. Daí a regra: tudo que o salvar leva é lido na hora e devolvido igual, e falta de qualquer campo é recusa.
11. **Permissão:** sem a permissão "Modify project area properties" a resposta é `400` `TeamOperationCanceledException` (CRJAZ6053E) com a ação negada.

**Liberações (`IWorkItemRestService/releases`):**
12. `GET …/releases?includeArchived=true&projectAreaItemId={pa}` → `{itemId, sequenceValue, isArchived, name, description, isFiltered, creationDate?}`; `creationDate` (ms) é a "Data da liberação" e só vem quando definida; lista vazia vem `null`.
13. `POST …/releases` (form; CSRF) com `projectAreaItemId` e `releases=[{…, "isModified": true}]`. Criar: sem `itemId`, `sequenceValue` = maior + 1, `creationDate` 0 sem data. Alterar e arquivar: o objeto lido com os campos novos. Cada POST só toca as liberações enviadas (as outras ficam). Não há exclusão na UI (só arquivar e desarquivar).

## Tools
| Tool | Registro | Parâmetros | Escreve |
|---|---|---|---|
| `list_releases` | sempre | `project`, `include_archived=False` | não |
| `create_iteration` | só com `ELM_ENABLE_ADMIN` | `project`, `name`, `start_date=None`, `end_date=None`, `parent=None`, `timeline=None`, `identifier=None`, `iteration_type=None`, `dry_run=True` | serviço interno |
| `update_iteration` | só com `ELM_ENABLE_ADMIN` | `project`, `iteration`, `name=None`, `start_date=None`, `end_date=None`, `parent=None`, `archived=None`, `iteration_type=None`, `dry_run=True` | serviço interno |
| `create_release` | só com `ELM_ENABLE_ADMIN` | `project`, `name`, `description=None`, `release_date=None`, `dry_run=True` | serviço interno |
| `update_release` | só com `ELM_ENABLE_ADMIN` | `project`, `release`, `name=None`, `description=None`, `release_date=None`, `archived=None`, `dry_run=True` | serviço interno |

`iteration`/`parent` = item id, uri de `list_iterations`, identificador ou nome único. `timeline` = id ou nome da linha do tempo. `release` = id ou nome. Datas = `AAAA-MM-DD` (meia-noite no fuso local do processo do servidor) ou ISO 8601 com fuso; gravadas e devolvidas em UTC.

## Critério de aceite (EARS)
**Registro**
- SE `ELM_ENABLE_ADMIN` estiver ausente ou com valor diferente de `1`, `true` ou `yes`, ENTÃO o sistema NÃO DEVE registrar `create_iteration`, `update_iteration`, `create_release` nem `update_release`.
- ENQUANTO `ELM_READ_ONLY` estiver ligado, o sistema NÃO DEVE registrar essas tools, mesmo com `ELM_ENABLE_ADMIN` ligado.
- O sistema DEVE registrar `list_releases` sempre, como somente leitura.
- O contrato das tools do lote DEVE ficar em `tests/contract/tools.admin.snapshot.json`, gerado por `scripts/update_contract.py`; o contrato padrão NÃO DEVE contê-las.

**Comportamento comum das escritas**
- O sistema DEVE ter `dry_run=True` por padrão; QUANDO `dry_run=True`, DEVE ler, validar e devolver `{"dry_run": true, "would_write", "warning"}` sem enviar escrita.
- QUANDO `dry_run=False`, o sistema DEVE enviar a escrita uma vez só (sem reenvio, inclusive em sessão expirada), reler o recurso e devolver `verified`.
- SE o servidor recusar (HTTP de erro ou falha SOAP dentro de um `200`), ENTÃO o sistema DEVE devolver erro com a mensagem do servidor.

**Iterações**
- QUANDO salvar a project area, o sistema DEVE enviar `stateId`, `processLocale`, `publicVisible`, `memberVisible`, `specificUserVisible` e `internalProcessProviderUUID` lidos na hora, com os valores lidos.
- SE a leitura da project area não trouxer qualquer um desses campos, ENTÃO o sistema DEVE recusar sem escrever.
- QUANDO `create_iteration` for chamada, o sistema DEVE criar a iteração no topo da linha do tempo (padrão: a do projeto) ou sob `parent`, com `identifier` (padrão: o nome).
- SE já existir, no mesmo lugar, iteração com o mesmo nome ou identificador (sem diferenciar maiúsculas), ENTÃO o sistema DEVE recusar sem escrever.
- SE a data de fim for anterior à de início, ou uma data for inválida, ENTÃO o sistema DEVE recusar sem escrever.
- QUANDO `update_iteration` receber `parent`, o sistema DEVE enviar o pai antigo sem o filho, o pai novo com o filho e o filho com o pai novo, e só considerar `verified` se o filho não estiver mais sob o pai antigo.
- SE `parent` for a própria iteração, um descendente dela, o pai atual, ou estiver em outra linha do tempo, ENTÃO o sistema DEVE recusar sem escrever.
- O sistema NÃO DEVE enviar o tipo da iteração em `update_iteration` se `iteration_type` não for passado.
- SE nenhum valor pedido mudar o estado atual, ENTÃO o sistema DEVE recusar sem escrever.

**Liberações**
- QUANDO `list_releases` for chamada, o sistema DEVE devolver as liberações em ordem de `sequenceValue`, sem as arquivadas salvo `include_archived=True`.
- QUANDO `create_release` for chamada, o sistema DEVE enviar uma liberação sem `itemId`, com `sequenceValue` = maior existente + 1.
- SE o nome já for usado por outra liberação, arquivada ou não, ENTÃO o sistema DEVE recusar sem escrever.
- QUANDO `update_release` for chamada, o sistema DEVE enviar a liberação lida com só os campos pedidos alterados.

## Neutralidade
Nenhum id, nome de processo, função ou tipo de iteração de uma organização no código, testes ou docs públicas. O tipo "nenhum" (`com.ibm.team.process.internal.iteration.type.none`) e `JTS-Sentinel-Id` são constantes do produto.

## Pendências
- **Acesso à project area de testes:** depois do incidente (G0 item 10), o usuário de teste não lê mais a project area. Um administrador dela precisa restaurar "Controle de acesso → membros da hierarquia da project area" e conferir o processo compartilhado e o idioma. Sem isso, a aceitação viva das tools (com o código desta SPEC) não foi feita; os passos 5–9 e 12–13 foram medidos com scripts que montam o mesmo corpo.
- **Iteração ligada à liberação** (campo "Iteração" da tela de liberação) e **mover entre linhas do tempo**: fora do escopo, sem evidência.

## Aceitação viva (23/dez/2026, project area de teste)

- **Tipo da iteração:** o salvar sem `iterationTypeItemId` responde `500` (`NullPointerException`) e não grava nada (a project area foi comparada antes e depois: só `accessTime` e `resultToken` mudam). Por isso `update_iteration` lê o tipo atual de cada iteração do salvar no Reportable REST (`/ccm/rpt/repository/foundation`, `iteration/iterationType/itemId`; vazio = `<None>`) e o devolve igual; leitura que falha é recusa, já no dry run.
- **Ciclo completo pelas tools:** `create_iteration`, `update_iteration` (nome e data de fim; arquivar), `create_release` e `update_release` (nome e arquivar) responderam `verified: true`. Em cada salvar de iteração a project area só mudou o próprio `stateId` e o `stateId` da linha do tempo; nas liberações a project area não mudou. Visibilidade, processo compartilhado e idioma ficaram iguais.
- **Arquivados ao fim:** todas as iterações e liberações de teste.
