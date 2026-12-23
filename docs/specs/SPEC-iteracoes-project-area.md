# SPEC — `list_iterations` e a descoberta de `plannedFor` só com iterações da project area pedida

**Status:** IMPLEMENTED (G3/G4; teste novo falha sem a correção) · **Release:** próxima (Unreleased) · **RFC-mãe:** n/a · **Depende de:** `SPEC-ccm-correcoes`
**Pesquisa:** leitura do feed de iterações e do documento de cada iteração · **Classe:** correção de defeito

## Problema
`GET /ccm/oslc/iterations?projectArea=<PA>` ignora o parâmetro `projectArea`: o servidor devolve as iterações de TODAS as project areas, em páginas (`oslc:nextPage`). `list_iterations` lia só a primeira página e devolvia iterações de outras áreas misturadas às da pedida. A escolha automática da iteração corrente em `create_workitem` (`_find_current_iteration`) tinha o mesmo defeito e podia gravar `rtc_cm:plannedFor` com uma iteração de outra área, que o servidor recusa (HTTP 500).

## Decisão
Uma única função, `oslc.project_iterations(project_url)`, serve as duas leituras: segue as páginas do feed (no máximo 100, para em URL repetida), lê o documento de cada iteração (8 leituras concorrentes) e fica só com as que têm `rtc_cm:projectArea` igual à project area pedida. O resultado entra no cache de descoberta por project area (`cache.get_or_fetch`, chave `iterations`), porque o percurso lê um documento por iteração do servidor inteiro. `update_workitem(planned_for=...)` recebe a URI do chamador e não consulta o feed; `get_plan_items(plan=...)` já passa por `list_iterations`.

## Critério de aceite (EARS)
- QUANDO `list_iterations` for chamada, o sistema DEVE devolver somente as iterações cujo `rtc_cm:projectArea` seja a project area pedida, em todas as páginas do feed.
- SE uma iteração não informar `rtc_cm:projectArea`, ENTÃO o sistema NÃO DEVE devolvê-la nem usá-la na descoberta.
- QUANDO a iteração corrente for descoberta para `create_workitem`, o sistema DEVE escolher apenas entre as iterações da project area pedida; SE só houver iteração corrente de outra área, ENTÃO NÃO DEVE definir `plannedFor`.
- O sistema NÃO DEVE seguir mais de 100 páginas nem repetir uma página já lida.
