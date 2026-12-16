# CLAUDE.md

**The instructions for this repository live in [AGENTS.md](AGENTS.md) and the
topic documents under [docs/agents/](docs/agents/).** Read those. This file
exists so that tools which look for `CLAUDE.md` find them. Do not restate a rule here.

## Working notes

Scratch space for facts that are true now and expected to change. Nothing here
is a rule; rules go in `docs/agents/`.

- `ibis` is paused (`source_state.paused`) since 2026-12-16. Its Power Pages
  portal, ibis.powerappsportals.com, answers every client, browsers included,
  with Azure's "403 - This web app is stopped". No replacement site was found:
  ibisadvisors.com does not answer, and ibisadvisors.org redirects to an
  unrelated realtor. The application forms on go.forms.app/tyradvisors still
  load, but they are not an index. The four stored listings stay as they were.
  Resume the source (`pause_source ibis false`) if the portal comes back, or
  point the adapter at a new site if one turns up.
