# Kilix 95 desktop

Runtime source from [Kilix](https://github.com/itsmygithubacct/kilix), pinned by
`upstream.json`. The manifest lists the SHA-256 of each committed upstream file
and, where adapted, the SHA-256 of the Batty copy. The GPLv3 license is included.
The pane SDK, geometry SDK, pane/tab command parser and frontend-context helper use the per-file
revision and source path recorded under `file_sources`. The context helper
is adapted to refresh Batty pane identities through its private control
adapter; `adapted_files` records that hash. The other modules are unchanged.
Batty's `kilix pane`, `kilix tab` and `kilix fullscreen` commands run this
parser through the bundled SDK and Batty's private control adapter.

`src/` preserves the source layout expected by the desktop. Its `kilix` and
`third_party/` symlinks point to Batty's launcher and the separately bundled
runtime dependencies. The desktop launcher sets `KILIX_HOME` to this tree and
uses the Batty Kitty-remote adapter for terminal-page and OS-window launches.
In bundled Batty mode, `kilix desktop --app ID` also accepts pinned catalog
application IDs and opens them through the desktop's managed XPane surface.
`kilix desktop --open PATH` sends an existing file or directory through the
desktop's file-association handler at startup.

The Settings app shows only shared choices implemented by Batty, writes the
shared settings file, and requests a live reload from the Batty frontend.
The desktop's original Kitty configuration editor is hidden in this mode.
Checkout-specific installer and update scripts are omitted. The bundled mode
uses Batty's Pane Center for the PTY Sessions action. Mux Terminal opens a
named persistent Batty session, and the source checkout's system update menu
is absent. This is a runtime subset, not a complete Kilix distribution.
Its adapted stream supervisor probes VA-API render nodes before enabling H.264
hardware encoding and falls back to a software encoder when necessary. It
shares the bundled application provider's pinned MediaMTX verification,
token-only WebRTC viewer access, LAN TLS requirement and Opus audio encoding.

Host-service SDK modules (`xapp`, `clipboard`, `browser_portals`,
`portal_bridge`, `notifications`, `accessibility_bus`, `capture_registry`) and
`openbox-pane.xml` come from Kilix revision
`4c5d0e17206ef199c34fa929e325f11c9c098cad`; per-file provenance is in
`upstream.json`. The X app environment adaptation removes inherited Batty
control routes. Application callers enable private D-Bus services; the desktop
retains its existing clipboard hub. Network/headless app launches omit host
clipboard relay and capture registration.
