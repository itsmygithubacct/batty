---
name: kilix-session-launch
description: Launch an explicitly requested coding client in a verified Batty pane or tab, preserving model and effort.
---

Use the Batty `kilix` executable selected for this session. Start with
`kilix agent-control context` and `kilix agent-control list`. A native identity
is the complete JSON object returned by context/list; preserve every field.
Reacquire it after reattachment or a stale-identity error. Never invent Kitty
broker IDs or password files. Context is discovery, not authorization.

From outside a pane, select both `--socket /absolute/frontend.sock` and
`--caller-pane ID`. A pane child cannot impersonate a different caller.
Use `kilix agent-control dump ID --lines 80` to inspect bounded screen text.
For input use `send ID --expect-identity 'IDENTITY_JSON' --text 'TEXT'`, adding
`--submit` only when Enter is intended. Client commands require the explicit
`--allow-command` switch. Each mutation may carry a unique `--operation-id`.
A repeated ID with changed arguments is rejected; an uncertain receipt must
be inspected, never automatically retried under a new ID.

`kilix action capabilities` describes the Batty action schema. Structured
requests use `batty.actions/v1` and source/target objects containing `pane_id`
and the full `identity`. Send JSON with `kilix action --request-json -` in the
same invocation. Successful host acceptance proves neither application
acknowledgment nor task completion. Inspect the actual client and its results.
For native idle-only agent mailboxes use `kilix ralph --help`; do not replace
that protocol with guessed keyboard input.

Use `agent-control new-tab ID --expect-identity IDENTITY_JSON --agent NAME --cwd DIR --title TITLE` or `split` with an explicit direction. Pass the requested `--model`, `--reasoning-effort`, prompt and resume ID without substitution. Use `--dry-run` to inspect a validated launch. A created pane does not prove client readiness. Folder trust and approval bypass require explicit operator intent.
