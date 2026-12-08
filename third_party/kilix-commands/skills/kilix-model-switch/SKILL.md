---
name: kilix-model-switch
description: Inspect and explicitly change a coding client model in Batty without guessing client readiness or confirmation.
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

First dump the intended pane and identify the actual coding client. Only send the exact model command explicitly requested by the operator, with --allow-command and a fresh identity. Inspect the resulting screen and report its literal confirmation; a host receipt does not prove the model changed. If readiness or command syntax cannot be established, ask the operator instead of guessing menus or keys.
