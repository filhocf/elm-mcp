# SPEC — Instalação first-class (Kiro/OpenCode/Hermes, Windows)

**Status:** IMPLEMENTED (G3, aguarda G4/G5) · **Release:** v0.9.0 · **RFC-mãe:** RFC-001 §5
**Pesquisa:** `pesquisa-apis-elm.md` (contexto de uso) · **Classe:** entregável de produto / adoção

## Meta

Usuário leigo instala e configura o elm-mcp sem fricção, em qualquer um dos três harnesses, com foco
especial em Windows. "Clonar/instalar → tem o MCP funcionando".

## Escopo

- Distribuição por PyPI + execução via `uvx elm-mcp` (zero clone, zero venv manual).
- Snippet único de configuração `mcpServers` que sirva Kiro, OpenCode e Hermes (documentado).
- Guia Windows em PowerShell nativo (sem WSL); `uvx` funciona no Windows.
- `login` guiado: URL → usuário → senha → testa conexão → grava (keyring, via `SPEC-credential-keyring`)
  com mensagem de erro clara.

- Skills empacotadas no wheel (fonte única: a pasta `skills/` do repositório, incluída via
  `[tool.hatch.build.targets.wheel.force-include]` como `elm_mcp/skills/`; sem cópia versionada).
- `elm-mcp skills list|install` e `elm-mcp configure`: comandos de CLI, não tools MCP (o contrato
  `tests/contract/tools.snapshot.json` não muda).

## Decisões de desenho

- **Destinos de skills** (pasta global do agente): Kiro `~/.kiro/skills/` (https://kiro.dev/docs/skills/);
  OpenCode `~/.config/opencode/skills/` (https://opencode.ai/docs/skills/); Hermes `$HERMES_HOME/skills`,
  padrão `~/.hermes/skills/` (confirmado no código do Hermes: `get_hermes_home() / "skills"` em
  `hermes_constants.py` e varredura recursiva de `SKILL.md` em `agent/skill_utils.py`). `--dest` substitui o padrão.
  No Windows usa-se `Path.home()` (`%USERPROFILE%`).
- **Arquivos de configuração do cliente**: Kiro `~/.kiro/settings/mcp.json`, chave `mcpServers`, entrada
  `{"command": "uvx", "args": ["elm-mcp"]}` (https://kiro.dev/docs/mcp/configuration/); OpenCode
  `~/.config/opencode/opencode.json` ou `opencode.jsonc`, chave `mcp`, entrada
  `{"type": "local", "command": ["uvx", "elm-mcp"]}` (https://opencode.ai/docs/mcp-servers/ e
  https://opencode.ai/docs/config/); Hermes `$HERMES_HOME/config.yaml` (padrão `~/.hermes/config.yaml`), chave
  `mcp_servers:`, entrada `command: "uvx"` + `args: ["elm-mcp"]` (referência `native-mcp.md` do Hermes,
  https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp). A entrada nunca leva senha: a credencial é do `login`.
- **JSON**: `json` da stdlib; o resto do arquivo é preservado (a formatação é normalizada para indentação de 2 espaços).
- **JSONC**: sem parser na stdlib. Escolha: se o arquivo for JSON válido (sem comentários nem vírgula final) é editado;
  caso contrário o comando RECUSA, não altera o arquivo e imprime o bloco para colar à mão (editar JSONC preservando
  comentários exigiria um parser próprio; o risco de corromper a configuração do usuário não compensa).
- **YAML**: sem PyYAML (não é dependência). Escolha: edição textual mínima só do caso seguro: acrescenta a chave
  `mcp_servers:` ao fim, ou insere a entrada `elm` dentro de um bloco `mcp_servers:` já existente, na indentação
  dele, sem tocar no resto. `mcp_servers` em forma inline/vazia (`{}`) é RECUSADO com instrução.
- **Entrada `elm` diferente já existente**: não é sobrescrita sem `--force`.

## Critério de aceite (EARS)

- QUANDO o usuário rodar `uvx elm-mcp`, o sistema DEVE iniciar o MCP server sem instalação manual de venv.
- O README DEVE conter um snippet `mcpServers` pronto para Kiro, OpenCode e Hermes.
- O guia de instalação DEVE cobrir Windows em PowerShell nativo (sem WSL).
- QUANDO o `login` guiado terminar, o sistema DEVE ter validado a conexão ao ELM e gravado a credencial
  no keyring; SE a conexão falhar, ENTÃO DEVE exibir erro claro (host/credencial).
- O wheel construído DEVE conter as seis `skills/*/SKILL.md` como `elm_mcp/skills/<nome>/SKILL.md`.
- QUANDO o usuário rodar `elm-mcp skills list`, o sistema DEVE listar cada skill empacotada com a sua versão e a versão do pacote.
- QUANDO o usuário rodar `elm-mcp skills install --agent kiro|opencode|hermes [--dest DIR] [--force]`, o sistema DEVE
  copiar as skills para a pasta global do agente (ou `DIR`) e informar, por skill, se instalou, sobrescreveu ou pulou.
- SE uma skill de mesmo nome já existir com conteúdo diferente, ENTÃO o sistema DEVE pulá-la e avisar, salvo com `--force`.
- QUANDO o usuário rodar `elm-mcp configure --client kiro|opencode|hermes [--file PATH] [--dry-run]`, o sistema DEVE
  gravar o bloco do servidor (`uvx elm-mcp`, sem senha) no arquivo do cliente preservando o restante, depois de criar
  um backup `<arquivo>.bak-<data>` do arquivo existente.
- ONDE `--dry-run` for informado, o sistema DEVE mostrar o diff e NÃO DEVE gravar o arquivo nem criar backup.
- SE o arquivo for JSONC com comentários ou YAML com `mcp_servers` inline, ENTÃO o sistema DEVE recusar, não alterar o
  arquivo e imprimir o bloco a adicionar manualmente.
- SE já existir uma entrada `elm` diferente, ENTÃO o sistema DEVE recusar, salvo com `--force`; SE for idêntica, DEVE
  informar que já está configurado e não criar backup.
- O README DEVE trazer a instalação em 3 passos (`login`, `configure`, `skills install`) com variante PowerShell.

## Gates
G0 → G3 (smoke de boot via uvx; teste do login guiado com mock) → G4 → G5. Depende de `SPEC-credential-keyring`.

## Fontes
- **F3**: convenção de distribuição `uvx` (orc-hestrator publica em PyPI e roda por entry point).
