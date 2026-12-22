# SPEC — Modo somente leitura do servidor (`ELM_READ_ONLY`)

**Status:** IMPLEMENTED (G4) · **Release:** a definir · **RFC-mãe:** n/a · **Pesquisa:** G0 de comparação com outro servidor ELM MCP (recomendação 3; só o conceito, código reimplementado) · **Classe:** configuração de servidor (nenhuma tool nova)

## Meta
Permitir que quem opera o servidor garanta, por configuração, que o agente não consiga alterar o ALM: com a variável ligada, as tools de escrita simplesmente não existem para o cliente MCP.

## Critério de aceite (EARS)
- O sistema DEVE ler a variável de ambiente `ELM_READ_ONLY` na partida do servidor; os valores `1`, `true` e `yes` (sem diferenciar maiúsculas, ignorando espaços nas pontas) ligam o modo.
- SE `ELM_READ_ONLY` não estiver definida, vazia ou tiver qualquer outro valor (`0`, `false`, `no`, texto livre), ENTÃO o sistema DEVE manter o comportamento atual: todas as tools registradas.
- ENQUANTO o modo estiver ligado, o sistema NÃO DEVE registrar nenhuma tool marcada como não somente leitura (`readOnlyHint=False`), incluindo `download_attachment`, que grava arquivo local. A decisão usa a marcação existente (`read_tool` versus `tool`/`local_write_tool`), nunca uma lista mantida à mão.
- ENQUANTO o modo estiver ligado, o sistema DEVE registrar todas as tools somente leitura sem alteração de nome, parâmetros ou comportamento.
- O sistema DEVE manter o contrato congelado (`tests/contract/tools.snapshot.json`) inalterado: o modo é de execução, o snapshot descreve o servidor com o padrão (desligado).
- A documentação pública (README, `docs/USAGE.md`) DEVE explicar como ligar o modo e que ele esconde as tools de escrita.

## Fora de escopo
- Recusar chamadas em runtime (a tool não existe, então não há o que chamar).
- Allowlist de escrita por tool, grupos de tools e auditoria (adiados; sem demanda).
- Comando `doctor`/diagnóstico: o repo não tem um hoje.
