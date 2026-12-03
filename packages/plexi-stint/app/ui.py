"""View builder: one pure function from the board model to a component tree.

Every rule (groups, order, nesting, counts, elapsed time) lives in app/model.py.
The host places the detail region and owns folding, movement and selection.
"""

from plexi_sdk.ui import (
    Actions,
    Badge,
    Banner,
    Button,
    Column,
    FooterKeys,
    HStack,
    ListBadge,
    ListGroup,
    ListItem,
    Markdown,
    SelectList,
    Text,
    TextInput,
    ViewRoot,
)

from app import model

VIEW_KEY = "stint-board"
LIST_KEY = "tasks"
TONES = {"info": "accent", "success": "success", "warning": "warning", "error": "danger"}
PRIORITY_TONE = {"p0": "danger", "p1": "warning", "p2": "neutral", "p3": "neutral", "p4": "neutral"}
STATE_TONE = {"active": "accent", "ready": "success", "blocked": "danger", "proposed": "warning", "backlog": "neutral"}
STATE_LABEL = {"active": "running", "ready": "ready", "blocked": "blocked", "proposed": "proposed", "backlog": "backlog"}
BLOCKED_TITLE = {
    "incompatible": "Incompatible stint version",
    "no_cli": "stint not found",
    "experiment_off": "Plexi CLI operations are turned off",
    "read_denied": "Reading tasks was not approved",
    "broken": "Cannot reach stint",
}
LAYER_BANNER = "Filter keys are on: pick states and priorities below."


def _waits(n):
    """Blockers the row's place in the outline does not already show."""
    ids = n["also"]
    return ("also " if n["parent"] else "waits on ") + (", ".join(ids) if len(ids) <= 2 else f"{ids[0]} +{len(ids) - 1}")


def _row_badges(n):
    """Least important last: the host drops badges from the right when narrow."""
    t = n["task"]
    out = []
    if n["frees"]:
        out.append(ListBadge(f"frees {n['frees']}", "success"))
    if n["elapsed"]:
        out.append(ListBadge(n["elapsed"], "neutral"))
    if t["priority"]:
        out.append(ListBadge(t["priority"], PRIORITY_TONE[t["priority"]]))
    if t["size"]:
        out.append(ListBadge(t["size"].upper(), "neutral"))
    if n["also"]:
        out.append(ListBadge(_waits(n), "neutral"))
    return out


def _item(n):
    t = n["task"]
    return ListItem(t["id"], f"{t['id']} {t['title']}", status=STATE_TONE.get(t["state"], "neutral"),
                    badges=_row_badges(n), children=[_item(c) for c in n["children"]])


def _banners(s):
    out = []
    if s["notice"]:
        out.append(Banner(s["notice"]["text"], tone=TONES.get(s["notice"]["tone"], "neutral")))
    if s["list_error"]:
        out.append(Banner(s["list_error"], tone="warning"))
    if s["write_blocked"]:
        out.append(Banner("Priority changes were not approved. Press E to ask again.", tone="neutral", title="read-only"))
    if s["layer"] == "filter":
        out.append(Banner(LAYER_BANNER, tone="accent", title="filters"))
    return out


def _filters(s):
    """Closed: one summary line that opens the layer. Open: every chip, with its count."""
    if s["layer"] != "filter":
        return [Actions([Button(model.filter_summary(s), on_click="filters")])]
    counts, pcounts = model.filter_counts(s), model.priority_counts(s)
    states = Actions([
        Button(f"{model.FILTER_LABEL[f]} {counts[f]}", on_click=f"filter:{f}", selected=s["filters"][f])
        for f in model.FILTERS
    ])
    priorities = Actions([
        Button(f"{p} {pcounts[p]}", on_click=f"pfilter:{p}", selected=s["priorities"][p]) for p in model.PRIORITIES
    ])
    return [states, priorities]


def _search(s):
    """The field exists only while searching; a kept query shows as one muted line."""
    if s["searching"]:
        return [TextInput("search", value=s["query"], on_change="search", on_submit="search-submit",
                          placeholder="Filter by id, title or area", autofocus=True,
                          on_cancel="search-cancel")]
    line = model.query_line(s)
    return [Text(line, tone="muted")] if line else []


def _list(s):
    if not s["loaded"]:
        return Column([Text("Loading tasks...", tone="muted"), Text(model.APPROVAL_HINT, tone="muted")])
    if not s["tasks"]:
        return Text("No open tasks: stint list returned nothing in this workspace.", tone="muted")
    groups = model.outline(s)
    if not groups:
        return Text(model.empty_text(s), tone="muted")
    return SelectList(
        groups=[ListGroup(g["key"], g["label"], items=[_item(n) for n in g["items"]]) for g in groups],
        key=LIST_KEY,
        initial_selection=s["selected"] or None,
        on_selection_change="select",
    )


REFS_SHOWN = 5
FREED_SHOWN = 8


def _refs(heading, pairs, total, shown=REFS_SHOWN):
    """A muted heading, then one elided line per task, at most ``shown`` of them."""
    lines = [Text(f"{i} {title}" if title else i, truncate=True) for i, title in pairs[:shown]]
    more = total - len(lines)
    if more > 0:
        lines.append(Text(f"and {more} more", tone="muted"))
    return [Text(heading, tone="muted"), *lines]


def _detail(s):
    task = model.selected_task(s)
    if task is None:
        return []
    facts = model.detail_facts(s)
    shown = model.shown_priority(task)
    badges = [Badge(STATE_LABEL.get(task["state"], task["state"]), color=STATE_TONE.get(task["state"], "neutral"))]
    if task["priority"]:
        badges.append(Badge(task["priority"], color=PRIORITY_TONE[task["priority"]]))
    if task["size"]:
        badges.append(Badge(f"size {task['size'].upper()}", color="neutral"))
    if facts["elapsed"]:
        badges.append(Badge(f"running {facts['elapsed']}", color="neutral"))
    out = [Text(f"{task['id']} {task['title']}", bold=True, size=15.0), HStack(badges)]
    if task["area"]:
        out.append(Text("Areas: " + ", ".join(task["area"]), tone="muted"))
    if facts["waits_on"]:
        out += _refs("Waits on", facts["waits_on"], len(facts["waits_on"]))
    if facts["freed"]:
        rows = [(f["id"], f"{f['title']} \u00b7 {f['state']}" + (f" \u00b7 {f['why']}" if f["why"] else "")) for f in facts["freed"]]
        out += _refs(f"Frees {facts['frees']}", rows, facts["frees"], FREED_SHOWN)
    busy = bool(s["edit"] and s["edit"]["state"] in ("sending", "reconciling"))
    locked = s["write_blocked"] or busy or s["phase"] != "ready"
    buttons = [Button(p, on_click=f"prio:{p}", selected=p == shown, disabled=locked) for p in model.PRIORITIES]
    edit = s["edit"]
    if edit and edit["state"] in ("conflict", "failed", "uncertain"):
        buttons.append(Button(f"Retry {edit['to']}", on_click="retry", style="primary"))
    out.append(Actions(buttons))
    if s["detail_error"]:
        out.append(Text(s["detail_error"], tone="warning"))
    elif s["detail"] is None:
        out.append(Text("Loading the task...", tone="muted"))
    else:
        out.append(Markdown(str(s["detail"].get("body") or "No description.")))
    return out


def _footer(s):
    keys = model.footer_keys(s)
    return [FooterKeys(keys)] if keys else []


def _subtitle(s):
    if s["phase"] != "ready" or not s["loaded"]:
        return None
    n, shown = len(s["tasks"]), len(model.visible_tasks(s))
    return f"stint {s['cli_version']} · {shown} of {n} tasks"


def build_view(s):
    if s["phase"] in BLOCKED_TITLE:
        body = [Text(BLOCKED_TITLE[s["phase"]], bold=True), Text(s["message"], tone="muted"),
                Actions([Button("Try again", on_click="refresh", style="primary")])]
        return ViewRoot(body, key=VIEW_KEY, title="Stint Board")
    if s["phase"] == "starting":
        body = [Text("Connecting to stint...", tone="muted"), Text(model.APPROVAL_HINT, tone="muted")]
        return ViewRoot(body, key=VIEW_KEY, title="Stint Board")
    body = [*_banners(s), *_filters(s), *_search(s), _list(s), *_footer(s)]
    return ViewRoot(body, key=VIEW_KEY, title="Stint Board", subtitle=_subtitle(s), detail=_detail(s), on_find="find")
