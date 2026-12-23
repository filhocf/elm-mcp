---
name: elm-workitems
description: "Search, read, create, update, transition and organize work items in an IBM ELM CCM (RTC / EWM) project area through elm-mcp, including parent/child hierarchy, iterations and workflow state changes, and list releases; with ELM_ENABLE_ADMIN=1, also create and change iterations (sprints) and releases. Use when managing tasks/stories, building a backlog hierarchy, assigning owners, planning into iterations, setting up sprints or releases, moving items through their workflow, or finding who changed what on an item and when (history)."
metadata:
  version: "0.5.0"
  keywords: "workitem, work item, ccm, rtc, ewm, task, story, backlog, iteration, sprint, release, deliverable, found in, timeline, plannedfor, transition, state, valid actions, required fields, parent, child, hierarchy, owner, custom fields, comment, link, history, audit, who changed, hours, timesheet, attachment, duplicate, if_exists, profile, elm"
---

# ELM Work Items — CCM / RTC / EWM

## Purpose

Manage work items in an IBM ELM **CCM** (RTC / EWM) project area: find them, read them,
create tasks and stories, build parent/child hierarchy, assign owners, plan them into
iterations, set custom fields, and move them through their workflow. Covers:
`list_workitems`, `get_workitem`, `create_workitem`, `update_workitem`,
`add_child_workitem`, `transition_workitem`, `list_iterations`, `get_plan_items`,
`inspect_workitem`, and the collaboration tools `add_comment`, `list_comments`,
`link_workitems`, `unlink_workitems`, `set_field`, `list_workflow`, `list_teams`, and the read-only hours and
attachment tools `list_time`, `get_hours`, `list_attachments`, `download_attachment`, and the hours writer `log_time`, plus `list_releases` and, opt-in, `create_iteration`, `update_iteration`, `create_release`, `update_release`.
Links from a work item to requirements and test artifacts are in the **`elm-traceability`** skill.

Category, iteration and custom `rtc_ext:*` attributes vary per project area and are **not**
hardcoded — discover them first with the **`elm-discovery`** skill.

## When to use

- Query or read work items; view a backlog hierarchy with child tasks.
- Create a task or story, optionally as a child of an existing item.
- Set owner, estimate, iteration (`plannedFor`) or project-specific custom fields.
- Move an item through its workflow (start / resolve / close / reopen).

## Prerequisites

- The `elm-mcp` MCP server is registered (typically `uvx elm-mcp`).
- Credentials via `elm-mcp login` or env `ELM_URL` / `ELM_USER` / `ELM_PASSWORD`.
- For creates/updates with project-specific fields: discover them first via
  `list_types` / `list_fields` / `inspect_workitem` — see the `elm-discovery` skill,
  `docs/TOOLS.md` and `docs/USAGE.md`.

## Workflow

### Read

1. **Query.** `list_workitems(project, query=None, limit=None, type=None, state=None,
   owner=None, planned_for=None)` runs an OSLC query. The filters (`type` id/alias/title,
   `state` id from `list_workflow` (a title only together with `type`), `owner` user id or URI,
   `planned_for` iteration URI) are sent to the server in
   `oslc.where` and combined with `query` only with `and` (no `or`); a value with a quote,
   angle bracket, backslash or non-printable character is refused. It follows the server's
   pages until `limit` items (default 50, max 1000; `limit` must be positive) and returns
   `{"items": [{id, title, type, status, owner}], "truncated": bool}`; `truncated=true` means
   there are more items. `search_requirements` and `search_testcases` use the same `{"items", "truncated"}` envelope
   (up to 1000 items; their items have their own fields), and `get_plan_items` adds a `truncated` key.
2. **Read one.** `get_workitem(id)` fetches a single work item by ID.
3. **Hierarchy view.** `get_plan_items(project, plan=None, item_ids=None)` returns backlog
   items with their child tasks expanded in one call. Select by `plan` (iteration-title
   substring) or by explicit `item_ids`.
4. **Iterations.** `list_iterations(project)` lists iterations (title, dates, URI) — use a
   URI as the `planned_for` value when assigning an item to an iteration.

### Create

5. **Discover first (if you need project-specific fields).** `list_types` / `list_fields`
   for the shape and required fields; `inspect_workitem(id)` to copy concrete values
   (category, iteration, custom attributes) from a real item.
6. **Create.** `create_workitem(project, title, type="task", description=None,
   parent_id=None, owner=None, filed_against=None, custom_fields=None, if_exists="error", verbose=False)`.
   It returns a short summary `{"id", "uri", "title", "type", "state", "created"}` (`id` is a string;
   a key the server did not give is `None`; `warning` is added when the item was found after the server
   refused the request); `verbose=True` returns the whole item (about 125 keys) plus `created`. With
   `if_exists="return"` the existing item has `created: false`; `type` comes from the duplicate check and `state` from one tolerant extra read of the item (both `None` if that read fails; same fill when the item shows up with a `warning`). `uri` is always the canonical item URL.
   `type` is any work item type of the project (id, title or alias from `list_types`; an ambiguous
   one is refused listing the ids).
   - **The tool never picks a category.** If `filed_against` is omitted it is not sent and the server
     applies its own default (often "Unassigned"), unless the local profile has a default for it
     (`defaults.<type id>`). If the server refuses the creation, the error carries its message, with a
     `list_fields` hint when the refusal concerns the category (for `The 'X' attribute needs to be set` the hint names the field titled X and its number of allowed values); pass `filed_against` explicitly (a
     category URI from `list_fields` or `inspect_workitem`). The iteration is auto-discovered.
   - **Required fields.** Missing required fields are filled from the local profile
     (`defaults.<type id>`; your explicit arguments win); any the shape still
     requires are refused, listed, **before** any write.
   - **Duplicates.** Before the POST the tool looks for a work item of the same type, normalized title
     and parent. `if_exists="error"` (default) refuses and names the existing one, `"return"` returns
     it with `created: false`, `"create"` creates anyway. After a 400/409 the check runs again before
     the single resend, and a timeout never resends the POST.
   - **Team area.** Take the `uri` of a team from `list_teams(project)` and pass
     `custom_fields={"rtc_cm:teamArea": {"rdf:resource": uri}}`. Writing `teamArea` this way was
     validated live on 24/nov/2026 (the stored value equals the `uri` from `list_teams`); `set_field` was not tried
     live for it (by reading the code it would send a plain string, so prefer `custom_fields`).
   Pass `parent_id` to create it already linked under a parent.
7. **Child item.** `add_child_workitem(parent_id, title, project, type="task", description=None,
   owner=None, if_exists="error", filed_against=None, custom_fields=None, verbose=False)` creates a work item
   linked as a child of `parent_id` (`filed_against`, `custom_fields` and `if_exists` as in
   `create_workitem`; it returns the same summary) — use this to build a backlog hierarchy under a story/epic.

### History

- `get_workitem_history(id, limit=50)` -> `{"id", "versions", "changes": [{"date", "author", "field", "from", "to"}], "truncated"}`:
  who changed what and when, newest first, one row per changed field. `field` is `summary`, `description`, `state`, `owner`,
  `type`, `priority`, `severity`, `planned_for`, `filed_against`, `due_date` or `tags`; `from`/`to` are text (`null` when empty).
  The first version is the creation, not a change. One read-only request; `truncated=true` means older changes were left out
  (raise `limit`, up to 500). Changes to other fields (links, custom attributes, attachments) are not listed.

### Collaboration

- `list_comments(id)` -> `[{"id", "author", "created", "text", "html"}]` (`html` is the body as the server stores it, `text`
  the readable PLAIN TEXT: `<br>` and block tags as newlines, other tags removed, entities decoded; never treat it as HTML, and links/images lose their `href`/`src` there, `html` keeps them); `add_comment(id, text)` sends
  the text HTML-escaped (line breaks as `<br/>`), POSTs once (never resent) and confirms the new
  comment by its id. It returns that comment in the same shape.
- `link_workitems(source, target, link_type)` / `unlink_workitems(...)`: work item to work item;
  `link_type` is `parent` (replaces the current parent), `blocks`, `depends_on`, `related`,
  `duplicate_of` or `resolves`; an item cannot be linked to itself. Confirmed by re-reading.
- `set_field(id, field, value)`: `field` is `prefix:name` (or a shape property name); it must be in
  the item's shape and not read-only (otherwise use `list_fields`); the value is converted to the
  field's range (integer, boolean, decimal) and an enumerated field takes the label (as `list_fields` shows it; an ambiguous label is refused listing the ids), the id or the URI.
- `list_workflow(project, type, refresh=False)`: states (`id`, `title`, `group`) and action ids for
  `transition_workitem`.
- `list_workitem_actions(id)`: the actions valid for THIS item in its current state, each with the
  `required_fields` the server demands to run it. Prefer it over `list_workflow` before a
  `transition_workitem`: fill the required fields first (`update_workitem`/`set_field`), then transition.
  Internal EWM service (read only).

### Hours and attachments

- `list_time(id)` -> entries of the item's time sheet (`person`, `date`, `hours`, `time_code`) and
  `total_hours`. `get_hours(item_ids=None, plan=None, project=None, group_by="person"|"item",
  max_entries=500, since=None, until=None)` sums hours for items and their direct children; above
  `max_entries` it returns a partial result (`partial`, `unread_entries`) instead of failing. `since` and
  `until` (inclusive `YYYY-MM-DD`) keep only the entries of that period (`entries_outside_period` counts the
  ones left out; an item with `timeSpent` and no entries is not summed while a period is set).
- `list_attachments(id)` -> metadata only. `download_attachment(id, attachment, dest, overwrite=False)`
  saves one attachment to a **local** file (it never writes to the ALM) and is therefore **not** read
  only: ask before running it. With `ELM_DOWNLOAD_DIR` set, `dest` must be inside it.
- `upload_attachment(id, path, name=None)` attaches a **local** file to the item (writes to the ALM). It
  is refused unless `ELM_UPLOAD_DIR` is set and `path` is inside it; ask before running it. If the link
  step fails the file stays as an unlinked attachment (the error gives its URI): do not retry blindly.
- `log_time(id, date, hours, time_code=None, comment=None, dry_run=True)` logs hours on a **Task**
  (`type` `task`) for the signed-in user (writes to the ALM). It is a dry run by default: call it first, read
  `would_write`, then repeat with `dry_run=False`; ask the user before the real call. `date` is `YYYY-MM-DD`
  and `hours` a number above 0 and at most 24. Use `list_time`/`get_hours` to read hours back. It refuses,
  writing nothing: an item that is not a `task`; an item whose owner is not the signed-in user (the server
  only lets the owner log time; set the owner first with `update_workitem(owner=...)` if the user agrees);
  a `time_code` the server does not offer for the project area (the error lists the valid ones; with
  several codes you must pass one, nothing is assumed); an identical entry that already exists (same
  user, day, duration and code), so a retry after an error does not duplicate. The save is sent once and
  never resent; if the answer says `verified: false` or the session expired, check `list_time` before
  calling again. It does not check your organization's rules (state, estimate, default code): apply
  those before calling. It uses an internal EWM service that may change between versions. Do not emulate
  hours by writing `rtc_cm:timeSpent` with `update_workitem`: `timeSpent` is only the total.

### Update & transition

8. **Update fields.** `update_workitem(id, title=None, description=None, owner=None,
   estimate_hours=None, planned_for=None, custom_fields=None, verbose=False)` — partial PUT with `If-Match`; returns
   `{"id", "uri", "title", "type", "state", "updated": true}` (the whole re-read item with `verbose=True`);
   pass only the fields you want to change (only those are sent). A stale ETag is a conflict error. Use `planned_for` (an iteration URI) to plan into a sprint.
9. **Change state.** `transition_workitem(id, action)` where `action` is the id (or id suffix,
   e.g. `a27`) of a workflow action of the item's workflow. A unique case-insensitive substring
   also works. The words `start`/`resolve`/`close`/`reopen` work only where your workflow's
   action ids contain them. If `action` is unknown or ambiguous the error lists the available ids;
   if the action does not change the state you get an error. **State changes go through the
   workflow action, not `update_workitem`** — you cannot set state by writing a field.

## Examples

```python
# Query / read
list_workitems(project="MY PROJECT (KEY)")
list_workitems(project="MY PROJECT (KEY)", query='dcterms:title="My Task"')
get_workitem(id="100300")

# Hierarchy view: backlog items of an iteration with child tasks expanded
get_plan_items(project="MY PROJECT (KEY)", plan="Sprint 12")

# Iterations (use a URI as planned_for)
list_iterations(project="MY PROJECT (KEY)")
# -> [{"title": "Sprint 12", "identifier": "...", "start_date": "...", "end_date": "...",
#      "uri": "https://elm.company.com/ccm/oslc/iterations/_ITERATION_OID"}, ...]

# --- Create ---
# Minimal (category + iteration auto-discovered)
create_workitem(project="MY PROJECT (KEY)", title="Implement login", type="task")
# -> {"id": "100301", "uri": "https://elm.company.com/ccm/resource/itemName/com.ibm.team.workitem.WorkItem/100301",
#     "title": "Implement login", "type": "Task", "state": "New", "created": True}

# Story with explicit, DISCOVERED project-specific fields
create_workitem(
    project="MY PROJECT (KEY)",
    title="User authentication",
    type="story",
    owner="jdoe",
    filed_against="https://elm.company.com/ccm/resource/itemOid/com.ibm.team.workitem.Category/_CATEGORY_OID",
    custom_fields={  # values discovered via list_fields / inspect_workitem, not invented
        "rtc_ext:com.example.team.workitem.attribute.severity": {
            "rdf:resource": "https://elm.company.com/ccm/oslc/enumerations/_PA_OID/.../literal.l10"
        }
    },
)

# Child task under a parent (build hierarchy)
add_child_workitem(parent_id="100300", title="Write login form", project="MY PROJECT (KEY)", type="task")

# --- Update ---
update_workitem(id="100300", owner="jdoe", estimate_hours=16)
update_workitem(
    id="100300",
    planned_for="https://elm.company.com/ccm/oslc/iterations/_ITERATION_OID",  # from list_iterations
)

# --- Transition (workflow action, NOT update_workitem) ---
transition_workitem(id="100300", action="a27")  # id suffix of a workflow action
transition_workitem(id="100300", action="start")  # only if a unique action id contains "start"
```

## Sprints and releases (planning administration)

`list_releases(project)` lists the releases (the "Found In" values); it is a read and always available.
Creating or changing iterations and releases changes the planning of the **whole project area**, so
`create_iteration`, `update_iteration`, `create_release` and `update_release` exist only when the server runs
with `ELM_ENABLE_ADMIN=1`. If they are missing, the operator did not enable them: say so, do not look for a
workaround.

1. **Read first.** `list_iterations(project)` (uri, identifier, dates) and `list_releases(project,
   include_archived=True)`.
2. **Dry run.** Call without `dry_run` (default `True`) and show the user `would_write` and `warning`.
3. **Ask.** Only after the user's explicit yes, call again with `dry_run=False`.
4. **Check** `verified`. `false`: read again before retrying; a write is never resent on its own.

Pitfalls (measured live):
- No delete: archive with `archived=True` (and `False` restores).
- `iteration`/`parent` accept the uri from `list_iterations`; a name works only when unique.
- A move (`update_iteration(parent=...)`) stays in the same timeline; children move with it.
- `update_iteration(iteration_type=...)` is not read back (the server does not report the type).
- Dates: `YYYY-MM-DD` is midnight in the server process's local time; pass ISO 8601 with offset to be exact.
- Permission is the server's: a refusal names the missing permission (e.g. "Modify project area properties").
- These use internal EWM services (no IBM support): after an upgrade they may fail with the server's message.

## Notes / Gotchas

- **`type`** on `create_workitem`: any type shown by `list_types` (precedence: exact id, then
  the last segment of the id, then title; two matches at the same level are an error).
- **Only URLs on the configured `ELM_URL` are followed** (next pages, workflow states, comments);
  anything else is refused.
- **State is a workflow action, not a field.** Use `transition_workitem(action=...)` with the id
  (or id suffix) of a workflow action; do not try to set state via `update_workitem`.
  The valid actions depend on the item's workflow and current state; a call with an
  unknown action returns the list of action ids.
- **Auto-discovery.** The category is **not** auto-discovered (see Create): pass `filed_against`
  when the server's default is not what you want. Current-iteration auto-discovery prefers bounded
  iterations (with an end date) — pass `planned_for` if your sprint is not picked up.
- **`custom_fields` are project-specific.** Discover the exact attribute URIs and allowed
  values with `list_fields` / `inspect_workitem` (see `elm-discovery`) — never hardcode the
  placeholder URIs above.
- **Updates are partial and ETag-based.** Pass only the fields you want to change; the ETag is
  handled for you.
- `list_iterations` fetches details per iteration and can be slow on projects with many.
- **`list_workitems(include_hidden=False)`** leaves out the states the local profile lists in
  `hidden_states` (never when you filter by `state`); with no profile nothing is hidden.
- **`transition_workitem`** resolves `action` as a real workflow action first (id, id suffix or unique
  substring); only if that fails does it try the profile's `action_aliases`, so an alias never hides a
  real action.
- Links to requirements and test artifacts (`link_artifacts`), and test cases (`elm-qm`), are covered
  by the **`elm-traceability`** and **`elm-qm`** skills.
