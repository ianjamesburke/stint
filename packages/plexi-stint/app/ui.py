"""View builders: pure functions from the board model to a component tree."""

from plexi_sdk.ui import (
    SPACE_XS,
    Actions,
    Badge,
    Banner,
    Button,
    Card,
    Column,
    EmptyState,
    FooterKeys,
    Heading,
    HStack,
    KeyValue,
    Scrollable,
    Section,
    SelectList,
    Spacer,
    SurfaceHeader,
    Text,
    TextInput,
)

from app import model

TONES = {"info": "accent", "success": "success", "warning": "warning", "error": "danger"}
PRIORITY_TONE = {"p0": "danger", "p1": "warning", "p2": "accent", "p3": "neutral", "p4": "neutral", "unset": "neutral"}
STATE_TONE = {"in-progress": "accent", "blocked": "danger", "ready": "success", "todo": "success"}
WIDE = 900  # below this the detail panel moves under the board


def _label(col):
    return "Unset" if col == "unset" else col.upper()


def _subtitle(s):
    if s["phase"] != "ready":
        return ""
    n = len(s["tasks"])
    shown = len(model.visible_tasks(s))
    count = f"{shown} of {n} tasks" if shown != n else f"{n} open tasks"
    return f"stint {s['cli_version']} · {count}"


def _banner(s):
    out = []
    if s["notice"]:
        out.append(Banner(s["notice"]["text"], tone=TONES.get(s["notice"]["tone"], "neutral")))
    if s["list_error"]:
        out.append(Banner(s["list_error"], tone="warning"))
    if s["write_blocked"]:
        out.append(Banner("Priority changes were not approved. Press E to ask again.", tone="neutral", title="read-only"))
    return out


def _meta(t):
    parts = [t["id"], t["state"]]
    if t["size"]:
        parts.append(t["size"].upper())
    if t["blockers"] and t["state"] != "blocked":
        parts.append("blocked")
    return " · ".join(parts)


def _lane(s, col, tasks):
    tone = PRIORITY_TONE[col]
    head = HStack([Badge(_label(col), color=tone), Text(f"{len(tasks)} task{'s' if len(tasks) != 1 else ''}", tone="muted")],
                  gap=SPACE_XS)
    if not tasks:
        return head
    ids = [t["id"] for t in tasks]
    rows = SelectList(
        [{"name": t["title"], "description": _meta(t)} for t in tasks],
        selected=ids.index(s["selected"]) if s["selected"] in ids else -1,
        on_select=f"col:{col}",
    )
    return Column([head, rows], gap=SPACE_XS)


def _blocks(body):
    """Task markdown as plain blocks: headings become bold labels, bullets get a dot."""
    out = []
    for line in str(body or "").splitlines():
        line = line.rstrip()
        if not line.strip():
            continue
        stripped = line.lstrip("#").strip()
        if line.startswith("#"):
            out.append(Text(stripped, bold=True, tone="accent"))
        elif line.lstrip().startswith(("- ", "* ")):
            out.append(Text("• " + line.lstrip()[2:]))
        else:
            out.append(Text(line))
    return out or [Text("No description.", tone="muted")]


def _detail(s):
    task = model.selected_task(s)
    if task is None:
        return Card([EmptyState("No task selected", "Use h j k l or click a task.")])
    shown = model.column_of(task)
    busy = bool(s["edit"] and s["edit"]["state"] in ("sending", "reconciling"))
    locked = s["write_blocked"] or busy or s["phase"] != "ready"
    buttons = [
        Button(p.upper(), on_click=f"prio:{p}", style="primary" if p == shown else "secondary", disabled=locked)
        for p in model.PRIORITIES
    ]
    edit = s["edit"]
    if edit and edit["state"] in ("conflict", "failed", "uncertain"):
        buttons.append(Button(f"Retry {edit['to']}", on_click="retry", style="primary"))
    badges = [Badge(_label(shown), color=PRIORITY_TONE[shown]), Badge(task["state"], color=STATE_TONE.get(task["state"], "neutral"))]
    if task["size"]:
        badges.append(Badge(f"size {task['size'].upper()}", color="neutral"))
    rows = [("id", task["id"])]
    if task["blockers"]:
        rows.append(("blocked by", ", ".join(task["blockers"])))
    detail = s["detail"]
    if detail and detail.get("area"):
        rows.append(("area", ", ".join(detail["area"])))
    if s["detail_error"]:
        body = [Text(s["detail_error"], tone="warning")]
    elif detail is None:
        body = [Text("Loading details...", tone="muted")]
    else:
        body = _blocks(detail.get("body"))
    return Card([
        Heading(task["title"]),
        HStack(badges, gap=SPACE_XS),
        KeyValue(rows),
        Section("Set priority", Actions(buttons)),
        Scrollable(Column(body, gap=SPACE_XS)),
    ])


def _board(s, width):
    if not s["loaded"]:
        return Text("Loading tasks...", tone="muted")
    if not s["tasks"]:
        return EmptyState("No open tasks", "stint list returned no active tasks in this workspace.")
    cols = model.grouped(s)
    lanes = Column([_lane(s, c, cols[c]) for c in model.COLUMNS])
    return Scrollable(lanes) if width >= WIDE else lanes


def _search(s):
    if s["searching"]:
        return HStack([
            Column([TextInput("search", value=s["query"], on_change="search", on_submit="search-submit",
                              placeholder="Filter by id or title", autofocus=True)], grow=True),
            Actions([Button("Done", on_click="search-done", style="primary"), Button("Clear", on_click="search-clear")]),
        ])
    if s["query"]:
        return HStack([Badge(f"Filter: {s['query']}", color="accent"), Text("/ to edit, Esc to clear", tone="muted")])
    return None


FOOTER = [
    ("h j k l", "move"),
    ("0-4", "set priority"),
    ("/", "filter"),
    ("R", "refresh or retry"),
]


def build_view(s, width):
    blocked = s["phase"] in ("incompatible", "no_cli", "read_denied", "broken")
    if blocked:
        title = {
            "incompatible": "Incompatible stint version",
            "no_cli": "stint not found",
            "read_denied": "Reading tasks was not approved",
            "broken": "Cannot reach stint",
        }[s["phase"]]
        main = [Spacer(grow=True), EmptyState(title, s["message"]),
                Actions([Button("Try again", on_click="refresh", style="primary")]), Spacer(grow=True)]
    elif s["phase"] == "starting":
        main = [Text("Connecting to stint...", tone="muted")]
    else:
        search = _search(s)
        board, detail = _board(s, width), _detail(s)
        if width >= WIDE:
            split = HStack([Column([board], grow=True), Column([detail], grow=True)], align="start", grow=True)
        else:
            split = Scrollable(Column([board, detail]))
        main = [*([search] if search else []), split]
    return Column([SurfaceHeader("Stint Board", _subtitle(s)), *_banner(s), *main, FooterKeys(FOOTER)], grow=True)
