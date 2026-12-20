# SPEC — Anexar arquivo a um work item (`upload_attachment`)

**Status:** IMPLEMENTED (G4; falta G5 e a aceitação viva; G0 feito: spike de 20/dez/2026 na project area de testes, viável) · **Release:** a definir · **Origem:** issue #97 · **Depende de:** `SPEC-ccm-interno` (anexos, leitura), `SPEC-paginacao-sessao`
**Classe:** escrita (a tool NÃO é somente leitura).

## Meta
Permitir que um agente anexe um arquivo local (por exemplo um documento Word) a um work item do CCM, com os mesmos cuidados de confinamento e tamanho das leituras de anexo, sem abrir caminho para exfiltrar arquivos do usuário.

## Evidência G0 (spike, work item de teste, ALM real)
1. O envio do arquivo é um `POST multipart/form-data` em `{ccm}/service/com.ibm.team.workitem.service.internal.rest.IAttachmentRestService/?projectId=<UUID da project area>&multiple=true`, com os cookies da sessão. O parâmetro `category` não é necessário e o nome do campo do arquivo não importa.
2. A resposta é HTTP 200 em HTML (`text/html`), com o JSON dentro de `<textarea>...</textarea>`: `{"files": [{"size", "name", "id", "type", "uuid", "url"}]}`. O arquivo fica órfão no repositório até ser ligado a um work item.
3. A ligação é um PUT parcial OSLC do work item com `If-Match` (ETag), na propriedade `rtc_cm:com.ibm.team.workitem.linktype.attachment.attachment`, reenviando os links existentes mais `{"rdf:resource": <url do anexo>}`.
4. A confirmação é a leitura: `list_attachments` mostra o anexo e `download_attachment` devolve os mesmos bytes (SHA-256 igual). Passaram: `.txt`, `.docx` (mime OOXML), nome com acento e espaço, 1 MB e 10 MB. Acima de 10 MB não foi medido.
5. Dois efeitos laterais: um upload cujo passo de ligação falha deixa um anexo órfão que só o administrador remove; e o upload repetido do mesmo arquivo cria outro anexo (não há deduplicação no servidor).

## Tool
| Tool | Retorno |
|---|---|
| `upload_attachment(id, path, name=None)` | `{"id", "name", "uri", "size", "type", "linked": true}` do anexo criado e ligado ao work item `id` |

## Critério de aceite (EARS)
- O sistema DEVE oferecer `upload_attachment` marcada como tool de escrita (NÃO somente leitura).
- SE `ELM_UPLOAD_DIR` não estiver definido, ENTÃO o sistema DEVE recusar o envio antes de qualquer leitura de arquivo ou requisição, dizendo que a variável precisa apontar para a pasta de onde os arquivos podem ser enviados. O padrão é negar: ler um arquivo local para enviá-lo ao servidor é exfiltração em potencial.
- QUANDO `ELM_UPLOAD_DIR` estiver definido, o sistema DEVE resolver `path` (links simbólicos e `..` incluídos) e recusar o que ficar fora dessa pasta.
- O sistema DEVE aceitar apenas arquivo regular existente e legível; diretório, dispositivo, FIFO ou caminho inexistente DEVE ser recusado antes de qualquer requisição.
- O sistema DEVE recusar arquivo maior que `ELM_MAX_UPLOAD_MB` (padrão 10; valor inválido ou não positivo vale o padrão), conferindo o tamanho antes de ler o conteúdo.
- O nome enviado DEVE ser `name` quando informado, senão o nome base de `path`; o sistema DEVE usar só o nome base (sem separadores de caminho), remover caracteres de controle, rejeitar nome vazio e limitar a 255 bytes UTF-8.
- O tipo de conteúdo DEVE ser deduzido da extensão e, sem dedução, `application/octet-stream`.
- QUANDO enviar, o sistema DEVE ler o work item (guardando o ETag), descobrir a project area do próprio item, enviar o arquivo, extrair o JSON da resposta e ligar o anexo com PUT parcial e `If-Match`, preservando os links de anexo já existentes.
- SE a resposta do envio não trouxer `files[0].url` legível, ENTÃO o sistema DEVE levantar `ToolError` sem tentar ligar nada.
- SE o envio der certo e a ligação falhar, ENTÃO o sistema DEVE levantar `ToolError` dizendo que o arquivo foi enviado, informando o URI do anexo e que ele ficou sem ligação, e NÃO DEVE reenviar o arquivo automaticamente.
- O sistema NÃO DEVE reenviar o POST do arquivo mais de uma vez por chamada (a política de reautenticação única de `_request` vale e é o limite).
- ONDE o work item já tiver anexo com o mesmo nome, o sistema DEVE enviar mesmo assim e DEVE avisar no retorno (`same_name_exists: true`); a decisão de não duplicar é de quem chama, que dispõe de `list_attachments`.
- O sistema NÃO DEVE registrar em log nem devolver caminho absoluto do arquivo local além do nome base, nem cabeçalhos de autenticação.
- O sistema DEVE ficar dentro da mesma origem do servidor configurado (`assert_same_origin`) e NÃO DEVE seguir a URL do anexo devolvida se ela estiver em outra origem.

## Definições que fecham ambiguidades (G3)
- A project area do envio vem do próprio work item: `rtc_cm:projectArea` (ou, na falta, `process:projectArea`), usando o UUID do último segmento do URI; sem nenhum dos dois, `ToolError` antes do envio. A aceitação viva confere o campo real.
- `name` vazio ou só espaços é tratado como não informado (vale o nome base de `path`); nome que fica vazio depois da limpeza é recusado.
- Nome acima de 255 bytes UTF-8 é truncado sem cortar caractere, preservando a extensão.
- A comparação de `same_name_exists` é exata (diferencia maiúsculas) sobre o nome já limpo.
- MB é 1024 × 1024 bytes.
- A mensagem de ligação falha contém o URI do anexo e o texto "not linked".

## Fora de escopo
- Remover ou substituir anexo (o servidor não permite remover o anexo órfão por esta via).
- Anexar em requisito (RM) e em caso de teste (QM): outro mecanismo.
- Gerar o documento (feito fora do elm-mcp).
- Acima de 10 MB: o teto real do servidor é desconhecido; o limite configurável protege.

## Gates
G3 (respx: sucesso com `.txt` e `.docx`; confinamento com `..` e link simbólico; sem `ELM_UPLOAD_DIR`; arquivo inexistente, diretório e FIFO; limite de tamanho antes de ler; nome com acento, separador e controle; resposta sem `url`; falha da ligação após o envio com o URI do órfão; ETag e `If-Match`; links existentes preservados; nome duplicado; reautenticação única; origem diferente) → G4 → G5 → aceitação viva na project area de testes.
