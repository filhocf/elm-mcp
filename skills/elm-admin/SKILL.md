---
name: elm-admin
description: "Administer the process of an IBM ELM CCM (EWM) project area through elm-mcp: create and rename team areas, add and remove team members, set their roles, create work item categories and assign teams to them. Use only when the project area lead asks for it and the server runs with ELM_ENABLE_ADMIN=1; these writes change the configuration of the whole team."
metadata:
  version: "0.1.0"
  keywords: "team area, team, member, role, roles, category, filed against, process, administration, admin, lead, ccm, ewm, rtc, elm"
---

# ELM Admin — teams, members, roles and categories (CCM / EWM)

## Purpose

Do the process administration a project area lead does in the web UI: `create_team_area`,
`rename_team_area`, `add_team_member`, `set_member_roles`, `remove_team_member`, `create_category`,
`assign_team_to_category`. Every one of them changes configuration shared by the **whole team**: who is a
member, which permissions people have, which team a work item goes to. A mistake affects every member of the
project area.

## When to use

- The user is the lead (or an administrator) of the project area and asks for one of these changes.
- The tools exist only when the server starts with `ELM_ENABLE_ADMIN=1`. If they are missing, the operator
  did not enable them: say so, do not look for a workaround.
- Not for work items: use `elm-workitems`. To pick a team for a work item, `list_teams` is enough.

## How

1. **Read first.** `list_teams(project, include_archived=True)` for team names and ids. For categories, the
   dry run of `create_category` shows the full path it would create.
2. **Dry run.** Call the tool without `dry_run` (default `True`). Show the user `would_write` and the
   `warning` (it says the change affects the whole team). For `assign_team_to_category`, show
   `teams_leaving`: a category keeps one team per development line, so the team of the same line is replaced.
3. **Ask.** Only after the user's explicit yes, call again with `dry_run=False`.
4. **Check.** Read `verified` in the answer. `false` means the server answered but the re-read did not show
   the change: read again (`list_teams`, a new dry run) before retrying. A write is never resent on its own.

## Pitfalls (measured live)

- `set_member_roles` makes the team roles exactly the list, but roles the user holds in a parent area (the
  project area) are inherited: they stay and come back in `inherited`. Remove them in the parent area, not
  here.
- `remove_team_member` then `add_team_member` for the same user: roles held before may come back.
- `user` is the user id (the last segment of `/jts/users/<id>`), not the display name or e-mail.
- `roles` take the id or the label of the team's process roles; a wrong one is refused with the list.
- Permissions are the server's: a 403 means the signed-in user is not allowed (usually not the lead).
- `create_category` and `assign_team_to_category` use an internal EWM service (no IBM support): if an
  upgrade breaks them, they fail with the server's message, they do not guess.
- Team names are kept unique in the project area (the tools resolve teams by name). The server may not list
  archived teams, so a name used by an archived team is not always detected.
- There is no delete or archive tool. Removing a team or category is done in the web UI.
