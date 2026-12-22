---
name: elm-reports
description: Find, describe and run the reports a team already built in the IBM ELM Jazz Reporting Service (Report Builder) through elm-mcp, read-only. Use when the user asks for a management view (hours, open items per team, defects, coverage) that an existing Report Builder report already answers, instead of querying work items one by one.
metadata:
  version: "0.1.0"
  keywords: "report, reports, report builder, jrs, jazz reporting service, dashboard, management, hours report, list reports, run report, elm"
---

# ELM Reports — Jazz Reporting Service (Report Builder)

## Purpose

Read the reports that already exist in the Report Builder (`/rs`) of an IBM ELM server: list them, see what
a report shows, and run it to get its rows. Covers `list_reports`, `get_report` and `run_report`. All three
are **read-only**; they never create, change or schedule a report.

## When to use

- The user wants a management view that a team report already gives (hours per person, items per state,
  defects per release, coverage). Running the saved report is cheaper and more faithful than rebuilding it
  from `list_workitems`.
- You need the columns or parameters of a report before showing its data.
- Do **not** use it to answer a question about one work item, requirement or test case: use
  `elm-workitems`, `elm-requirements` or `elm-qm`.

## Flow

1. `list_reports(query=None, limit=50)` -> `{"items": [{id, title, creator, visibility, modified}], "total",
   "scanned", "truncated"}`. The server returns only URLs, so each title costs one read. Without `query`
   only the first `limit` definitions are read; with `query` (text in the title, case-insensitive) up to 400
   are inspected. `truncated: true` means definitions were left unread: refine the `query`.
2. `get_report(id)` -> title, description, creator, visibility, `columns` (`name`, `title`, `type`,
   `aggregate`) and `parameters`. Use it to explain to the user what the report shows before running it.
3. `run_report(id, limit=100, timeout=300)` -> `{"columns": [names], "rows": [{column: text}],
   "truncated"}`. The report runs with its **saved** defaults (parameters are not passed). Start with a small
   `limit` (5 to 20) and raise it only when needed.

## Notes / Gotchas

- **Running is expensive on the server.** Run one report at a time, with a small `limit` first. Some reports
  take minutes; `timeout` bounds the wait and a timeout is a `ToolError`.
- **The query id is not the report id.** Pass the report id from `list_reports`; the tool resolves the query
  id (`reportQuery`) by itself.
- **Private reports.** A private report of another user can be described (`get_report`) but the server
  refuses to run it (403 -> `ToolError`). Ask the owner to share it, or pick a public one.
- **No Report Builder.** If the server has no Report Builder (`/rs/application-about` answers 404), the tools
  fail with a clear `ToolError`.
- **Authentication** is the same JTS login of the other tools. A fresh session may get a 401 with
  `x-jazz-web-oauth-url`; the tool follows that URL once (same origin only) and retries.
- Finding a report by title can read up to 400 definitions (about 20 s); keep the `query` specific.
