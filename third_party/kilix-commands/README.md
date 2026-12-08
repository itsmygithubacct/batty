# Standalone Kilix commands

`upstream.json` records the Kilix revision and the SHA-256 digest of each
vendored source file. The manifest records separate revisions for Ralph and
the older agent workflow. Locally adapted files have separate digests.
The vendored tmux controller retains its original license and provenance.

The launcher exposes session, agent, skills, desktop control, models, wizard,
tmux and backup commands before starting the graphics frontend. The adapters
in `tools/` select Batty storage and enforce offline acquisition settings.
The backup adapter maps Batty's desktop roots into its own archive format.
