# pyright: reportInvalidTypeForm=false
# Annotations here name types built at import time from the registries, which a static checker cannot see.
"""MCP server over the store, for agents and chat apps (Claude, ChatGPT): every read and write the web app has.

Streamable HTTP at HW_MCP_BASE_URL + /mcp. Sign-in is OAuth: FastMCP's OIDC proxy lets MCP clients register
themselves (DCR), then sends the user to the upstream OIDC provider (HW_MCP_OIDC_CONFIG_URL), which decides
who may sign in. It never starts without that: there is no unauthenticated mode. Client registrations and
upstream tokens are kept encrypted under FASTMCP_HOME; losing them means reconnecting, nothing else.

`search` and `fetch` have the shapes ChatGPT's connectors and deep research expect; the other tools take typed
filters (the JSON tree of `filters`, as pydantic models in mcp_models.py) and return the same fields as the web
API, minus the applicant's PDFs; every tool's parameters and output have a JSON Schema, sent with its `$defs` (not
expanded, which would repeat the filter schema in every place it is used). The write tools are the web app's
mutations, thin adapters over the same domain functions: saved views, tracker rows (Status/Notes, new rows) and
links (tracker.py), source controls and listing overrides (control.py), the profile (profiles.py). Each
write is logged at INFO with its caller (the OAuth subject).
`graphql` runs read-only queries in-process against the web app's own schema (web/schema.py, `schema.graphql`);
`graphql_mutation` runs mutations, with a context marked trusted (OAuth already decided who may call it), so they
skip the browser's same-origin check. The web app's /graphql never sets it.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import json
import logging
import os
from dataclasses import asdict
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.oidc_proxy import OIDCProxy
from graphql import (
    FieldNode,
    FragmentDefinitionNode,
    GraphQLSyntaxError,
    InlineFragmentNode,
    OperationDefinitionNode,
    parse,
)
from pydantic import Field
from sqlalchemy.engine import Engine
from strawberry.types.graphql import OperationType as Op

from . import control, profiles, queries, tracker, views
from . import filters as F
from . import mcp_models as M
from .eligibility import Profile
from .models import NotFound, Refused
from .notify import digest
from .web.hosts import AllowedHosts
from .web.schema import context, schema

log = logging.getLogger("housing_watch")
REFUSALS = (NotFound, Refused, views.ViewError, F.FilterError)  # the domain's refusals: the caller's to fix, not bugs
READ = {"readOnlyHint": True, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}
DELETE = {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": False}
FILTERS = (
    "Filters are objects with a key per field holding its operators, all of which must hold, e.g. "
    '{"verdict": {"in": ["eligible"]}, "borough": {"in": ["Brooklyn", "Queens"]}, "units": {"rent": {"le": 3000}, '
    '"size": {"in": ["studio", "1br"]}}, "commute": {"le": 45}, "last_changed": {"last": {"amount": 7, "unit": '
    '"days"}}}. Unit conditions hold together on one unit. `filter_fields` lists every field and its operators.'
)
OVERRIDE_FIELDS = (
    "published fields to set: title, url, address, borough, status (open/waitlist/upcoming/unknown/closed), kind "
    "(re-rental/lottery/waitlist/homeownership), deadline (YYYY-MM-DD), senior_only, outside_nyc, notes; null "
    "clears a nullable one. Replaces the previous override's fields."
)
OVERRIDE_UNITS = (
    "replaces the source's units outright: [{size, rent, ami, unit_no, set_aside, available, chart_year, bands: "
    "[{household, income_min, income_max}]}]; null keeps the source's units"
)
GQL = (
    "Lists are Relay connections: `{ listings(filter: { verdict: { in: [eligible] }, units: { rent: { le: 3000 } } "
    "}, first: 20) { total edges { node { key title } } page_info { has_next_page end_cursor } } }`, the next page "
    "with `after: <end_cursor>`. Enum values are GraphQL names (`Staten_Island`, `_1br`, `re_rental`). The result "
    "is free-form: whatever the query selects. Errors carry `extensions.code`."
)


def _summary(x: queries.ListingSummary):
    return M.ListingModel.model_validate(queries.public(x))


def caller() -> str:
    """Who is calling, for the audit log: the OAuth subject and email, nothing else."""
    from fastmcp.server.dependencies import get_access_token

    t = get_access_token()
    if t is None:
        return "anonymous"
    c = t.claims or {}
    who, email = c.get("sub") or t.client_id, c.get("email") or c.get("preferred_username")
    return f"{who} <{email}>" if email else str(who)


def brief(v) -> str:
    """An argument in a few characters: objects by their keys, lists by their length."""
    if hasattr(v, "model_dump"):
        v = v.model_dump(mode="json", by_alias=True, exclude_none=True)
    if isinstance(v, dict):
        return "{" + ",".join(v) + "}"
    if isinstance(v, list):
        return f"[{len(v)}]"
    r = repr(v)
    return r if len(r) <= 80 else r[:77] + "..."


def _errors(out) -> str:
    """A GraphQL result's error codes, for the audit log."""
    errs = out.get("errors") if isinstance(out, dict) else None
    return f" errors: {','.join(str((e.get('extensions') or {}).get('code')) for e in errs)}" if errs else ""


def _event(e: queries.EventView) -> M.Change:
    """The event with its detail as GraphQL reads it (queries.event_detail), flattened."""
    out = {"at": e.at, "type": e.type, "source": e.source, "key": e.key, "title": e.title or e.summary,
           "verdict": e.verdict, "first_run": e.baseline}  # fmt: skip
    match queries.event_detail(e):
        case queries.ListingChange() as d:
            out |= {"changes": d.changes, "noise": d.noise}
        case queries.PageChange() as d:
            out |= {"added": d.added[:15], "new_links": d.new_links}
        case queries.SourceFailure() as d:
            out["error"] = d.error
    return M.Change(**out)


def _parse(query: str):
    """(the document, None), or (None, the syntax error as a result)."""
    try:
        doc = parse(query)
    except GraphQLSyntaxError as e:
        return None, {"data": None, "errors": [e.formatted]}
    return doc, None


async def _execute(query: str, variables: dict | None, allowed: Op, other: str, ctx: dict) -> dict:
    """The document run against the web schema, when it has only `allowed` operations; `other` says where the rest
    go. A syntax error comes back as a result, like any GraphQL error."""
    doc, bad = _parse(query)
    if bad:
        return bad
    if {d.operation.value for d in doc.definitions if isinstance(d, OperationDefinitionNode)} - {allowed.value}:
        raise ToolError(f"this tool runs {allowed.value} operations only; {other}", log_level=logging.INFO)
    res = await schema.execute(query, variables, context_value=ctx, allowed_operation_types={allowed})
    return {"data": res.data, "errors": [e.formatted for e in res.errors or []]}


def _mutations_run(bound: dict) -> str:
    """The mutations a document runs, for the audit log: its operations' root fields, through fragments."""
    doc, _ = _parse(bound["query"])
    defs = doc.definitions if doc else []
    frags = {d.name.value: d for d in defs if isinstance(d, FragmentDefinitionNode)}
    names, seen = [], set()

    def walk(sel) -> None:
        for f in sel.selections:
            if isinstance(f, FieldNode):
                names.append(f.name.value)
            elif isinstance(f, InlineFragmentNode):
                walk(f.selection_set)
            elif f.name.value in frags and f.name.value not in seen:  # seen: a fragment cycle never ends
                seen.add(f.name.value)
                walk(frags[f.name.value].selection_set)

    for d in defs:
        if isinstance(d, OperationDefinitionNode):
            walk(d.selection_set)
    return f"mutations={','.join(names) or '?'} variables={brief(bound.get('variables') or {})}"


def build(engine: Engine, p: Profile | None = None, auth=None):
    """The MCP server. `p` pins the profile (tests); by default each call reads the one in force (profiles.py)."""

    def P() -> Profile:  # noqa: N802 - reads like the constant it replaces
        return p if p is not None else profiles.current(engine)

    def tool(annotations: dict, args=None, more: str = ""):
        """mcp.tool, with the domain's refusals as clean tool errors, and every write logged with its caller.
        `args` summarizes the arguments for the log (default: brief() of each); `more` extends the docstring."""

        def deco(fn):
            sig, writes = inspect.signature(fn), not annotations.get("readOnlyHint")

            def audit(kw: dict, outcome: str) -> None:
                if writes:
                    bound = sig.bind(**kw).arguments
                    said = args(bound) if args else " ".join(f"{k}={brief(v)}" for k, v in bound.items())
                    log.info("mcp write %s by %s: %s%s", fn.__name__, caller(), said, outcome)

            @contextlib.contextmanager
            def refusals(kw: dict):
                try:
                    yield
                except REFUSALS as e:
                    audit(kw, f" refused: {e}")
                    raise ToolError(str(e), log_level=logging.INFO) from None  # the caller's to fix: not an error

            if inspect.iscoroutinefunction(fn):

                @functools.wraps(fn)
                async def run(**kw):  # pyright: ignore[reportRedeclaration]  # one of the two runs is defined
                    with refusals(kw):
                        out = await fn(**kw)
                    audit(kw, _errors(out))
                    return out
            else:

                @functools.wraps(fn)
                def run(**kw):
                    with refusals(kw):
                        out = fn(**kw)
                    audit(kw, _errors(out))
                    return out

            doc = " ".join(x for x in (inspect.getdoc(fn), more) if x)
            return mcp.tool(annotations=annotations, description=doc)(run)

        return deco

    mcp = FastMCP(
        "housing-watch",
        instructions=(
            "NYC affordable-housing listings scraped hourly from ~48 sources, judged against one applicant's "
            "profile (`profile` reads it, `set_profile` changes it and re-judges everything). "
            "verdict is eligible / possible / excluded with a reason; commute is transit minutes to work; "
            "application is the stage from the applicant's tracker. Read with search/fetch, find_*, "
            "recent_changes, overview, saved_views, tracker_board, profile or `graphql` (queries only). Write with "
            "the view, tracker (rows' Status/Notes, new rows, links), override (correct a listing; kept across "
            "scrapes), source (run now, pause) and profile tools, or `graphql_mutation`. " + FILTERS
        ),
        auth=auth,
        mask_error_details=True,  # a bug's text stays in the log; refusals and bad arguments still say what
        dereference_schemas=False,  # $defs once per tool; expanded, the filter schema repeats in every use
    )

    @tool(READ)
    def search(query: str) -> M.SearchResults:
        """Search listings by building name, address, neighborhood, borough or notes. Returns ids for `fetch`."""
        res = queries.search_listings(engine, queries.ListingQuery([], query, offset=0, limit=20), P())
        return M.SearchResults(results=[M.SearchHit(id=x.key, title=f"{x.title} ({x.verdict})", url=x.url)
                                        for x in res.items])  # fmt: skip

    @tool(READ)
    def fetch(id: str) -> M.Document:
        """One listing by id (a `search` result or listing key): units, verdict, commute, tracker stage, history."""
        d = queries.listing_detail(engine, id, P())
        if d is None:
            raise NotFound(f"No such listing: {id}")
        body = asdict(d) | {"summary": _summary(d.summary).model_dump(mode="json"),
                            "events": [_event(e).model_dump(mode="json") for e in d.events]}  # fmt: skip
        return M.Document(id=id, title=d.summary.title, url=d.summary.url, text=json.dumps(body, default=str),
                          metadata=M.FetchMetadata(verdict=d.summary.verdict))  # fmt: skip

    @tool(READ)
    def find_listings(
        filter: Annotated[M.ListingFilter | None, Field(description=FILTERS)] = None,
        q: Annotated[str, Field(description="free-text search")] = "",
        sort: Annotated[
            list[M.ListingSort], Field(description="first decides, the rest break ties; empty: by verdict")
        ] = [],  # noqa: B006
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
        show_gone: Annotated[bool, Field(description="removed listings too")] = False,
    ) -> M.ListingsPage:
        """Listings matching a filter, one row per building/opportunity. Removed listings are hidden unless
        show_gone is set or a condition asks about removal (gone_since)."""
        conds = views.conds("listings", M.tree(filter))
        lq = queries.ListingQuery(conds, q, M.sorts("listings", sort), offset, limit, show_gone)
        res = queries.search_listings(engine, lq, P())
        return M.ListingsPage(items=[_summary(x) for x in res.items], total=res.total, next_offset=res.next_offset,
                              verdict_counts=M.VerdictCounts(**res.verdict_counts))  # fmt: skip

    @tool(READ)
    def find_units(
        filter: Annotated[M.ListingFilter | None, Field(description=FILTERS)] = None,
        q: str = "",
        sort: list[M.UnitSort] = [],  # noqa: B006
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
        show_gone: Annotated[bool, Field(description="units of removed listings too")] = False,
    ) -> M.UnitsPage:
        """Individual units or rent tiers (size, rent, AMI, income band) with their listing and verdict; unit
        conditions hold on the row's own unit. Removed listings' units are hidden as in find_listings."""
        uq = queries.ListingQuery(views.conds("units", M.tree(filter)), q, M.sorts("units", sort), offset, limit,
                                  show_gone)  # fmt: skip
        res = queries.search_units(engine, uq, P())
        return M.UnitsPage(items=[M.UnitModel.model_validate(queries.public(u)) for u in res.items],
                           total=res.total, next_offset=res.next_offset)  # fmt: skip

    @tool(READ)
    def recent_changes(
        filter: Annotated[
            M.EventFilter | None,
            Field(
                description='event conditions, e.g. {"type": {"in": ["changed", "new"]}, "at": {"last": {"amount": 2, '
                '"unit": "days"}}}; listing conditions go under "listing", e.g. {"listing": {"verdict": {"in": '
                '["eligible"]}}}'
            ),
        ] = None,  # fmt: skip
        include_noise: Annotated[bool, Field(description="status flaps to/from 'unknown'")] = False,
        before: Annotated[int | None, Field(description="next_before from the previous page")] = None,
    ) -> M.Changes:
        """What happened, newest first: new, changed (with what changed), closed, removed, reopened listings,
        watched pages that changed, and sources failing or recovering."""
        page = queries.events(engine, views.conds("events", M.tree(filter)), before=before, limit=100, p=P())
        items = [_event(e) for e in page.items]
        return M.Changes(items=[e for e in items if include_noise or not e.noise], total=page.total,
                         next_before=page.next_before)  # fmt: skip

    @tool(READ)
    def overview() -> M.OverviewResult:
        """Counts by verdict and status, eligible listings open now, recent activity, failing sources, and the
        digest email that would go out next."""
        o = queries.overview(engine, P())
        built = digest.build(engine, P())
        return M.OverviewResult.model_validate(asdict(o) | {
            "eligible_now": [_summary(x) for x in o.eligible_now],
            "recent": [_event(e) for e in o.recent],
            "next_digest": built[1] if built and built[0] else None,
        })  # fmt: skip

    @tool(READ)
    def sources() -> list[M.SourceModel]:
        """Every source: last success, failures, listing counts, schedule."""
        return [M.SourceModel.model_validate(asdict(x)) for x in queries.sources(engine, P())]

    @tool(READ)
    def filter_fields(page: views.Page = "listings") -> list[M.FieldInfo]:
        """The fields filters can use on a page, with their path in the filter, type, operators and values."""
        return [M.FieldInfo(name=f.name, path=list(f.path), label=f.label, group=f.group, type=f.type,
                            ops=list(F.OPS[f.type]), choices=list(f.choices))
                for f in views.FIELDS[page].values()]  # fmt: skip

    @tool(READ)
    def saved_views() -> list[M.ViewModel]:
        """Every saved view (named filter, search, sort and columns of a page) with its current match count."""
        return [M.ViewModel.of(v) for v in views.with_counts(engine, P())]

    @tool(READ)
    def tracker_board() -> M.TrackerModel:
        """Every row of the applicant's tracker, by stage: its stage history, cells and matched listings.
        `row_key` is what `link_tracker` takes."""
        return M.TrackerModel.model_validate(asdict(queries.tracker_board(engine, P())))

    @tool(WRITE)
    def create_view(
        name: Annotated[str, Field(description=f"1 to {views.MAX_NAME} characters")],
        state: Annotated[M.ViewState, Field(description="Its page is the view's page. " + FILTERS)],
        is_default: Annotated[bool, Field(description="the page opens on it")] = False,
    ) -> M.ViewModel:
        """Save a view of a page."""
        return M.ViewModel.of(views.create(engine, state.state(), name, is_default, P()))

    @tool(WRITE)
    def change_view(
        id: int,
        name: str | None = None,
        state: Annotated[M.ViewState | None, Field(description="for the view's own page; replaces it whole")] = None,
        is_default: bool | None = None,
        move: Annotated[views.Move | None, Field(description="one place among the page's views")] = None,
    ) -> M.ViewModel:
        """Rename a view, replace its state, set or clear it as its page's default, or move it one place."""
        v = views.change(engine, id, name=name, state=state.state() if state else None, is_default=is_default,
                         move=views.MOVES[move] if move else 0, p=P())  # fmt: skip
        return M.ViewModel.of(v)

    @tool(WRITE)
    def duplicate_view(id: int) -> M.ViewModel:
        """A copy of a view, named "<name> (copy)" (the name shortened to fit)."""
        return M.ViewModel.of(views.duplicate(engine, id, P()))

    @tool(DELETE)
    def delete_view(id: int) -> M.Deleted:
        """Delete a saved view."""
        views.delete(engine, id)
        return M.Deleted(id=id)

    @tool(WRITE | {"idempotentHint": True})
    def link_tracker(
        listing_key: str,
        row_key: Annotated[str | None, Field(description="a `tracker_board` row; null: the listing is in no row")],
    ) -> M.TrackerLinkModel:
        """Link a listing to a tracker row by hand, overriding automatic matching, or mark it as in no row."""
        tracker.link(engine, listing_key, row_key)
        return M.TrackerLinkModel.model_validate(asdict(queries.tracker_link(engine, listing_key, P())))

    @tool(WRITE | {"idempotentHint": True})
    def unlink_tracker(listing_key: str) -> M.TrackerLinkModel:
        """Drop a manual tracker link: the listing goes back to automatic matching."""
        tracker.unlink(engine, listing_key)
        return M.TrackerLinkModel.model_validate(asdict(queries.tracker_link(engine, listing_key, P())))

    @tool(WRITE)
    def write_tracker(
        row_key: Annotated[str, Field(description="a `tracker_board` row")],
        status: Annotated[
            str | None, Field(description=f"one of {', '.join(tracker.STAGES)}; empty clears it; null: unchanged")
        ] = None,  # fmt: skip
        notes: Annotated[str | None, Field(description="the row's Notes; empty clears them; null: unchanged")] = None,
    ) -> M.TrackerWrite:
        """Set a tracker row's Status (its application stage) and/or Notes."""
        kw = {k: v for k, v in (("status", status), ("notes", notes)) if v is not None}
        tracker.write(engine, row_key, **kw)
        return _row(row_key)

    @tool(WRITE)
    def add_tracker_row(listing_key: str, status: str | None = None, notes: str | None = None) -> M.TrackerWrite:
        """Add a tracker row for a listing (Property: its title; Apply / Source: its link), linked to it."""
        return _row(tracker.add_row(engine, listing_key, status, notes))

    def _row(key: str) -> M.TrackerWrite:
        r = next(r for r in tracker.load(engine)[0] if r.row_key == key)
        return M.TrackerWrite(row_key=key, status=r.status, notes=r.notes)

    def _src(name: str) -> M.SourceState:
        st = control.state(engine, name)
        return M.SourceState(source=name, paused=st[0], next_due=st[1])

    @tool(WRITE | {"idempotentHint": True})
    def run_source(source: str) -> M.SourceState:
        """Run a source at the next tick (within a minute), ending any refusal backoff. Refused while paused."""
        control.run_now(engine, source)
        return _src(source)

    @tool(WRITE | {"idempotentHint": True})
    def pause_source(
        source: str, paused: Annotated[bool, Field(description="false resumes it, due at once")]
    ) -> M.SourceState:
        """Pause a source (no runs until resumed) or resume it."""
        control.set_paused(engine, source, paused)
        return _src(source)

    def _listing(key: str) -> M.Document:
        return fetch(id=key)

    @tool(WRITE | {"idempotentHint": True})
    def set_override(
        listing_key: str,
        fields: Annotated[dict | None, Field(description=OVERRIDE_FIELDS)] = None,
        units: Annotated[list[dict] | None, Field(description=OVERRIDE_UNITS)] = None,
        reason: str | None = None,
    ) -> M.Document:
        """Correct a listing: replace its override with these fields and/or units, kept over the source's values on
        every scrape (the source's own values are kept beside it). Verdicts, filters and the digest see the
        corrected listing at once. Returns the listing as `fetch` does; its `override` says what is set."""
        control.set_override(engine, listing_key, fields, units, reason)
        return _listing(listing_key)

    @tool(DELETE)
    def clear_override(listing_key: str) -> M.Document:
        """Drop a listing's override: it reads as its source publishes it again."""
        control.clear_override(engine, listing_key)
        return _listing(listing_key)

    @tool(READ)
    def profile() -> M.ProfileModel:
        """The applicant profile every verdict is judged against, and whether the owner set it (custom) or it is
        the HW_* env vars'."""
        return M.ProfileModel(**asdict(P()), custom=profiles.is_set(engine))

    @tool(WRITE | {"idempotentHint": True})
    def set_profile(
        household: int | None = None,
        income: Annotated[int | None, Field(description="annual household income, dollars")] = None,
        sizes: list[M.SizeName] | None = None,
        excluded_boroughs: list[M.BoroughName] | None = None,
    ) -> M.ProfileModel:
        """Change the applicant profile (fields left out keep their values); every verdict is re-judged at once."""
        q = profiles.update(engine, household, income, sizes, excluded_boroughs)  # type: ignore[arg-type]
        return M.ProfileModel(**asdict(q), custom=True)

    @tool(WRITE | {"idempotentHint": True})
    def reset_profile() -> M.ProfileModel:
        """Go back to the HW_* env vars' profile."""
        return M.ProfileModel(**asdict(profiles.reset(engine)), custom=False)

    @tool(READ, more=GQL)
    async def graphql(query: str, variables: dict | None = None) -> dict:
        """Run a read-only GraphQL query against the web app's schema (mutations: `graphql_mutation`). Introspect
        it first: `{ __schema { queryType { fields { name description } } } }`."""
        return await _execute(query, variables, Op.QUERY, "use graphql_mutation for mutations",
                              context(engine, P()))  # fmt: skip

    @tool(DELETE, args=_mutations_run, more=GQL)
    async def graphql_mutation(query: str, variables: dict | None = None) -> dict:
        """Run a GraphQL mutation against the web app's schema: createView, changeView, duplicateView, deleteView,
        linkTracker, unlinkTracker, writeTracker, addTrackerRow, runSource, pauseSource, setOverride, clearOverride,
        setProfile, resetProfile (the same writes as the other tools). Introspect it with `graphql`:
        `{ __schema { mutationType { fields { name description } } } }`."""
        return await _execute(query, variables, Op.MUTATION, "use graphql for queries",
                              context(engine, P(), trusted=True))  # fmt: skip

    return mcp


def auth_from_env():
    """The OIDC proxy from HW_MCP_* settings; raises when any is missing, so the server never runs open."""
    need = ("HW_MCP_BASE_URL", "HW_MCP_OIDC_CONFIG_URL", "HW_MCP_CLIENT_ID", "HW_MCP_CLIENT_SECRET", "HW_MCP_JWT_KEY")
    missing = [k for k in need if not os.environ.get(k)]
    if missing:
        raise RuntimeError(f"mcp: set {', '.join(missing)}")
    return OIDCProxy(
        config_url=os.environ["HW_MCP_OIDC_CONFIG_URL"],
        client_id=os.environ["HW_MCP_CLIENT_ID"],
        client_secret=os.environ["HW_MCP_CLIENT_SECRET"],
        jwt_signing_key=os.environ["HW_MCP_JWT_KEY"],
        base_url=os.environ["HW_MCP_BASE_URL"],
        audience=os.environ["HW_MCP_CLIENT_ID"],  # the upstream access token is for this client, not any
        forward_resource=False,  # the upstream issues tokens for its client, not for the MCP resource URL
        required_scopes=["openid"],
        valid_scopes=["openid", "email", "profile", "offline_access"],
        extra_authorize_params={"scope": "openid email profile offline_access"},  # offline_access: refresh tokens
    )


def app(engine: Engine, p: Profile | None = None):
    # FastMCP's own Host/Origin guard compares hostnames only, and its Origin check sees http behind Traefik's TLS,
    # so it would refuse the browser's https Origin on the OAuth consent POST. web/hosts.py checks the Host alone.
    return AllowedHosts(build(engine, p, auth_from_env()).http_app(path="/mcp"))
