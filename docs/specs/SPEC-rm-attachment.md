# SPEC — Anexar arquivo a um requisito do RM (`upload_requirement_attachment`)

**Status:** IMPLEMENTED (G4; aceitação viva feita; falta G5) · **Release:** a definir · **Origem:** necessidade de manter um documento (por exemplo Word) junto de um requisito do DOORS Next · **Depende de:** `SPEC-attachment-upload` (salvaguardas do arquivo local), `SPEC-rm-create-requirement` (escrita RDF/XML com ETag)
**Classe:** escrita (`upload_requirement_attachment`); leitura (`list_requirement_attachments`).

## Meta
Permitir que um agente anexe um arquivo local a um requisito do RM, com as mesmas salvaguardas do `upload_attachment` (opt-in `ELM_UPLOAD_DIR`, teto `ELM_MAX_UPLOAD_MB`, arquivo aberto uma vez sem seguir link simbólico, erro que nomeia o anexo órfão), e listar o que está anexado.

## Evidência G0 (spike na project area de testes, DOORS Next 7.0.1)
1. A fábrica de requisitos (`requirementFactory`) e `/rm/storage` só aceitam RDF/XML (415 e 400 com outro tipo); `/rm/resources` exige um cabeçalho privado da interface web (403). Não servem para enviar bytes.
2. O envio é `POST {rm}/wrappedResources?projectURL=<URL da project area>&configuration.context=<stream>&artifactType=<URI de um shape de requisito>` com os bytes crus no corpo e `Content-Type` igual ao tipo do arquivo. Resposta 201 com `Location` apontando para `{rm}/resources/WR_...`. Sem `artifactType` a resposta é 400 (NullPointerException); sem `projectURL`, 400 ("formato do artefato null").
3. O artefato criado é um requisito (`rm#Requirement` e `jazz_rm#WrapperResource`), na pasta raiz, com `wrappedResource` (URL dos bytes, `{rm}/wrappedResources/WR_...`) e `wrappedResourceContentType`. O cabeçalho `Slug` é ignorado: o título nasce vazio.
4. O título (`dcterms:title`) se define depois, com PUT RDF/XML e `If-Match` (ETag) no próprio artefato. O download dos bytes usa o título como nome do arquivo.
5. A ligação ao requisito é um PUT RDF/XML com `If-Match` no requisito, acrescentando a propriedade `http://www.ibm.com/xmlns/rdm/types/Embedding` com `rdf:resource` do artefato. O shape do requisito não oferece um link do tipo "anexo"; `Embedding` foi aceito (200).
6. A confirmação é a leitura: `get_requirement` do requisito mostra a propriedade `Embedding` (o prefixo é gerado pelo servidor, por exemplo `j.0`), o artefato mostra título, tipo e `wrappedResource`, e o GET dos bytes devolve o conteúdo enviado.
7. O tamanho máximo do servidor não foi medido (orçamento de dois envios). Vale o teto do pacote.
8. Efeitos laterais: o artefato é um requisito de fato (aparece em consultas do projeto); o envio repetido cria outro artefato; um envio cujo passo de título ou de ligação falha deixa um artefato órfão.

## Tools
| Tool | Retorno |
|---|---|
| `upload_requirement_attachment(requirement_uri, path, name=None)` | `{"id", "name", "uri", "size", "type", "linked": true}` do artefato criado e ligado ao requisito |
| `list_requirement_attachments(requirement_uri)` | lista de `{"uri", "name", "identifier", "type", "download_uri"}` dos artefatos de arquivo ligados por `Embedding` |

## Critério de aceite (EARS)
- O sistema DEVE oferecer `upload_requirement_attachment` marcada como tool de escrita e `list_requirement_attachments` marcada como somente leitura.
- ENQUANTO `ELM_READ_ONLY` estiver ativo, o sistema NÃO DEVE registrar `upload_requirement_attachment`.
- SE `ELM_UPLOAD_DIR` não estiver definido, ENTÃO o sistema DEVE recusar o envio antes de qualquer leitura de arquivo ou requisição, dizendo que o envio está desabilitado ("disabled") até a variável ser definida.
- O sistema DEVE aplicar ao arquivo as mesmas regras do `upload_attachment`: confinamento a `ELM_UPLOAD_DIR` (links simbólicos e `..` resolvidos), só arquivo regular, teto `ELM_MAX_UPLOAD_MB` conferido antes de ler, abertura única com `O_NOFOLLOW`, nome base limpo (sem separador, controle ou categoria `Cf`, até 255 bytes UTF-8), tipo de conteúdo pela tabela do pacote e depois `mimetypes`.
- O sistema DEVE validar o arquivo e o nome ANTES de qualquer requisição.
- O sistema DEVE recusar `requirement_uri` que não seja `http`/`https`, que contenha `>` ou que esteja fora da origem do servidor configurado (`assert_same_origin`), antes de enviar bytes.
- QUANDO enviar, o sistema DEVE, nesta ordem: (1) ler o requisito em RDF/XML guardando o ETag e extraindo `process:projectArea` e `oslc:serviceProvider`; (2) enviar os bytes com `POST {rm}/wrappedResources` (`projectURL`, `configuration.context` quando o projeto expõe um stream, `artifactType`); (3) definir o título do artefato com o nome limpo; (4) ligar o artefato ao requisito com PUT e `If-Match` usando o ETag lido em (1), preservando o restante do requisito.
- O `{rm}` DEVE ser derivado da URI da project area (parte anterior a `/process/project-areas/`), nunca fixo no código.
- O `artifactType` DEVE ser, nesta ordem de preferência, o valor de `ELM_RM_ATTACHMENT_TYPE` (deve ser a URI de um shape de requisito, como mostra `list_types`), quando definido, ou o `oslc:instanceShape` do próprio requisito.
- SE o requisito não trouxer ETag, ou não trouxer `process:projectArea`, ENTÃO o sistema DEVE recusar antes do envio.
- SE a resposta do envio não trouxer `Location` legível na mesma origem, ENTÃO o sistema DEVE levantar `ToolError` dizendo que um artefato órfão pode ter sido criado e informando o nome enviado, sem tentar ligar nada.
- SE o envio der certo e o título ou a ligação falhar (inclusive erro de rede, 412 de ETag e tempo esgotado), ENTÃO o sistema DEVE levantar `ToolError` com o URI do artefato e o texto "not linked", e NÃO DEVE reenviar os bytes.
- O sistema NÃO DEVE reenviar o POST dos bytes mais de uma vez por chamada (a política de reautenticação única de `_request` é o limite).
- O sistema NÃO DEVE registrar em log nem devolver caminho absoluto do arquivo local além do nome base.
- SE `ELM_RM_ATTACHMENT_TYPE` estiver definido e não for uma URI `http`/`https`, ENTÃO o sistema DEVE recusar antes do envio; SE o requisito não trouxer `oslc:instanceShape` e a variável não estiver definida, ENTÃO o sistema DEVE recusar antes do envio.
- QUANDO listar, o sistema DEVE ler o requisito, localizar as propriedades `Embedding` (pelo namespace `http://www.ibm.com/xmlns/rdm/types/`, qualquer prefixo), ler cada alvo (no máximo 100, até 8 leituras simultâneas) e devolver só os que são `jazz_rm#WrapperResource`; alvo de outro tipo é ignorado; alvo ilegível DEVE gerar `ToolError` nomeando o URI.

## Definições que fecham ambiguidades (G3)
- O nome enviado é o título do artefato; `name` em branco vale o nome base de `path`.
- `size` é o tamanho em bytes enviados; `type` é o tipo de conteúdo enviado; `id` é o `dcterms:identifier` lido do artefato (ou `null` se a leitura não trouxer).
- `configuration.context` é o primeiro stream do componente do projeto (o mesmo que `search_requirements` usa); o requisito em outro stream ou baseline não é tratado.
- Sem deduplicação: enviar o mesmo arquivo duas vezes cria dois artefatos; quem chama dispõe de `list_requirement_attachments`.

## Fora de escopo
- Remover ou substituir o anexo (use `delete_requirement` no URI do artefato, se o papel permitir).
- Ligar por outro tipo de link (o servidor aceitou `Embedding`; não há tipo "anexo" no shape testado).
- Tamanho acima do teto configurável (o limite real do servidor é desconhecido).
- Anexar em caso de teste (QM) ou em work item (CCM, já existe `upload_attachment`).

## Gates
G3 (respx: sequência GET, POST, PUT do título, PUT do vínculo; cabeçalhos e parâmetros do POST; bytes idênticos; confinamento, FIFO, tamanho, nome; sem `ELM_UPLOAD_DIR`; origem estrangeira; ETag e `If-Match`; corpo do requisito preservado; órfão em cada falha; `ELM_READ_ONLY`; listagem com prefixo arbitrário e alvo que não é arquivo) → G4 → G5 → aceitação viva.

## Aceitação viva (project area de testes)
Executada com o pacote já implementado: um requisito de teste; um envio por `upload_requirement_attachment` com `.txt`; `list_requirement_attachments` mostra o artefato; `get_requirement` mostra a propriedade `Embedding`; o download dos bytes de `download_uri` é idêntico ao arquivo. Resultado registrado abaixo.

Resultado (23/dez/2026, DOORS Next 7.0.1 SR1, com `artifactType` = tipo do próprio requisito, sem `ELM_RM_ATTACHMENT_TYPE`):
- `upload_requirement_attachment` com um `.docx` binário de 2052 bytes devolveu `{id, name, uri, size: 2052, type: <mime OOXML>, linked: true}`.
- `list_requirement_attachments` listou o artefato novo e o do spike, com nome, identificador, tipo e `download_uri`.
- `get_requirement` mostrou a propriedade `Embedding` com os dois artefatos (prefixo gerado pelo servidor).
- O GET de `download_uri` devolveu o tipo OOXML e o mesmo SHA-256 do arquivo enviado.
- O artefato ficou com o tipo do requisito e o título pedido.
- Não medido: tamanho máximo do servidor (acima de 2 KB só os testes com respx); papel sem permissão de criar artefato (a falha viria como erro do POST).
