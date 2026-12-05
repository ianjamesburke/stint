"""Pure board model: state in, (state, requests) out. No SDK imports, no I/O.

``main.py`` maps SDK events onto these functions and turns the returned
requests into ``CliOperation`` effects. Every state change that depends on a
stint reply happens here, so the conflict and uncertainty rules are testable
without a host.
"""

import copy
import json
import re
from datetime import datetime

# The Stint CLI release this package is built for. Checked against Cargo.toml.
EXPECTED_STINT = "0.4.3"

PRIORITIES = ["p0", "p1", "p2", "p3", "p4"]

# State filters, in button order, with the stint list state each one shows.
FILTERS = ["running", "ready", "blocked", "proposed", "backlog"]
FILTER_STATE = {"running": "active", "ready": "ready", "blocked": "blocked", "proposed": "proposed", "backlog": "backlog"}
FILTER_LABEL = {"running": "Running", "ready": "Ready", "blocked": "Blocked", "proposed": "Proposed", "backlog": "Backlog"}
# Keys of the filter layer (entered with f). Never h/j/k/l: the host owns those on keyed lists.
LAYER_STATE_KEYS = {"r": "running", "y": "ready", "w": "blocked", "p": "proposed", "b": "backlog"}
LAYER_LEAVE_KEYS = ("escape", "enter", "f")
LAYER_RESET_KEY = "c"
FILTERS_ON_AT_START = {"running", "ready", "blocked"}

# Outline groups, in order, as (key, label). A root task's group follows its state.
GROUPS = [
    ("running", "Running"),
    ("next", "Up next"),
    ("waiting", "Waiting on work outside this list"),
    ("proposed", "Proposed"),
    ("backlog", "Backlog"),
]
FLAT_STATES = ("proposed", "backlog")
GROUP_OF_STATE = {"active": "running", "ready": "next", "blocked": "waiting", "proposed": "proposed", "backlog": "backlog"}
# Each refresh is an audited, consented process launch: keep it rare.
REFRESH_MS = 30000
TIMER_REFRESH = 1

OP_VERSION = "stint.version"
OP_LIST = "stint.list"
OP_SHOW = "stint.show"
OP_SET = "stint.set_priority"

INSTALL_HELP = "Install the matching CLI and board: see the Stint README, section 'Plexi board'."
# Plexi parks a request until the person approves it and does not tell the plugin, so every waiting screen says where to look.
APPROVAL_HINT = "If this stays, Plexi is waiting for you to approve a stint command: press Cmd+I."

# Pre-launch refusals that mean the person said no or the grant is missing.
WRITE_BLOCKING = {"denied", "capability_missing", "disabled"}
# Outcomes where stint may or may not have applied the change.
UNCERTAIN = {"timeout", "cancelled", "output_too_large", "bad_output", "launch_failed"}

_VERSION = re.compile(r"(\d+\.\d+\.\d+)")


def new_state():
    return {
        "phase": "starting",  # starting | ready | incompatible | no_cli | experiment_off | read_denied | broken
        "cli_version": "",
        "message": "",
        "tasks": [],
        "loaded": False,
        "list_error": "",
        "detail": None,
        "detail_error": "",
        "selected": "",
        "query": "",
        "filters": {f: f in FILTERS_ON_AT_START for f in FILTERS},
        "priorities": {p: False for p in PRIORITIES},  # none on = every priority, unset included
        "layer": "main",  # main | filter
        "clock": 0.0,  # epoch seconds, set by main.py; elapsed time reads only this
        "searching": False,
        "write_blocked": False,
        "edit": None,
        "notice": None,
        "visible": True,  # until PaneHidden
        "focused": False,  # only a FocusGained event enables periodic refresh
        "seq": 0,
        "queue": [],
        "inflight": None,
    }


def shown_priority(task):
    return task.get("priority") or "unset"


def matches(task, query):
    q = query.strip().lower()
    if not q:
        return True
    return any(q in v.lower() for v in (task["id"], task["title"], task.get("priority") or "", *task.get("area", [])))


def selected_priorities(s):
    return [p for p in PRIORITIES if s["priorities"][p]]


def _priority_ok(s, task):
    chosen = selected_priorities(s)
    return not chosen or task.get("priority") in chosen


def visible_tasks(s):
    on = {FILTER_STATE[f] for f, enabled in s["filters"].items() if enabled}
    return [t for t in s["tasks"] if t["state"] in on and matches(t, s["query"]) and _priority_ok(s, t)]


def filter_counts(s):
    """Tasks per state filter under the text and priority filters, whether or not the state filter is on."""
    counts = {f: 0 for f in FILTERS}
    by_state = {v: k for k, v in FILTER_STATE.items()}
    for t in s["tasks"]:
        f = by_state.get(t["state"])
        if f and matches(t, s["query"]) and _priority_ok(s, t):
            counts[f] += 1
    return counts


def priority_counts(s):
    """Tasks per priority chip under the text and state filters, whether or not the chip is on."""
    on = {FILTER_STATE[f] for f, enabled in s["filters"].items() if enabled}
    counts = {p: 0 for p in PRIORITIES}
    for t in s["tasks"]:
        if t.get("priority") in counts and t["state"] in on and matches(t, s["query"]):
            counts[t["priority"]] += 1
    return counts


def _join(words, last):
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + f" {last} " + words[-1]


def empty_text(s):
    """One plain line for a filtered-out list: what is on, and how to turn more on."""
    on = [f for f in FILTERS if s["filters"][f]]
    off = [f for f in FILTERS if not s["filters"][f]]
    lkey = {f: k.upper() for k, f in LAYER_STATE_KEYS.items()}
    if not on:
        keys = _join([lkey[f] for f in off], "or")
        return f"Every state filter is off. Turn on {_join([FILTER_LABEL[f] for f in off], 'or')} (F then {keys})."
    state = "every state on" if not off else _join([FILTER_LABEL[f] for f in on], "and") + " on"
    chosen = selected_priorities(s)
    query = s["query"].strip()
    head = f'Nothing matches "{query}" with {state}' if query else f"Nothing to show with {state}"
    head += (f", priority {_join(chosen, 'or')}." if chosen else ".")
    parts = []
    if off:
        parts.append(f"turn on {_join([FILTER_LABEL[f] for f in off], 'or')} (F then {_join([lkey[f] for f in off], 'or')})")
    if chosen:
        parts.append(f"turn off {_join(chosen, 'or')} (F then {_join([p[1] for p in chosen], 'or')}, or C to reset)")
    if query:
        parts.append("clear the text filter")
    if not parts:
        return head
    text = ", or ".join(parts)
    return f"{head} {text[0].upper()}{text[1:]}."


def filter_summary(s):
    """One line for the closed filters: states, priorities, and the key that opens them."""
    on = [FILTER_LABEL[f] for f in FILTERS if s["filters"][f]]
    states = "All states" if len(on) == len(FILTERS) else ", ".join(on) if on else "No states"
    chosen = selected_priorities(s)
    return " \u00b7 ".join([states, *([", ".join(chosen)] if chosen else []), "f filters"])


def query_line(s):
    """The one muted line shown while a kept query filters the list and the field is closed."""
    q = s["query"].strip()
    return f'Filter "{q}" \u00b7 \u2318F edit \u00b7 Esc clear' if q and not s["searching"] else ""


def footer_keys(s):
    """(key, label) pairs for the host-drawn footer, by what the keyboard does right now."""
    if s["phase"] != "ready":
        return []
    if s["searching"]:
        return [("Enter", "keep"), ("Esc", "clear")]
    if s["layer"] == "filter":
        return [(k, FILTER_LABEL[f].lower()) for k, f in LAYER_STATE_KEYS.items()] + [
            ("0-4", "priority"), (LAYER_RESET_KEY, "reset"), ("Esc", "done")]
    keys = [("j/k", "move"), ("0-4", "priority"), ("f", "filters"), ("\u2318F", "search"), ("r", "refresh")]
    if s["write_blocked"]:
        keys.append(("e", "ask again"))
    if s["notice"] or s["query"].strip():
        keys.append(("Esc", "clear"))
    return keys


def set_clock(s, now):
    s = copy.deepcopy(s)
    s["clock"] = float(now)
    return s


def toggle_filter(s, name):
    if name not in FILTERS:
        raise KeyError(f"unknown state filter {name!r}; expected one of {FILTERS}")
    s = copy.deepcopy(s)
    s["filters"][name] = not s["filters"][name]
    return _keep_selection_visible(s)


def toggle_priority(s, name):
    if name not in PRIORITIES:
        raise KeyError(f"unknown priority filter {name!r}; expected one of {PRIORITIES}")
    s = copy.deepcopy(s)
    s["priorities"][name] = not s["priorities"][name]
    return _keep_selection_visible(s)


def reset_filters(s):
    """State and priority chips back to their defaults; the text query stays."""
    s = copy.deepcopy(s)
    s["filters"] = {f: f in FILTERS_ON_AT_START for f in FILTERS}
    s["priorities"] = {p: False for p in PRIORITIES}
    return _keep_selection_visible(s)


def enter_filter_layer(s):
    s = copy.deepcopy(s)
    s["layer"] = "filter"
    return s, []


def leave_filter_layer(s):
    s = copy.deepcopy(s)
    s["layer"] = "main"
    return s, []


def layer_key(s, key):
    """Keys owned by the filter layer. None: not a layer key (main layer, any other key)."""
    if s["layer"] == "main":
        return enter_filter_layer(s) if key == "f" else None
    if key in LAYER_LEAVE_KEYS:
        return leave_filter_layer(s)
    if key in LAYER_STATE_KEYS:
        return toggle_filter(s, LAYER_STATE_KEYS[key])
    if key in "01234" and len(key) == 1:
        return toggle_priority(s, f"p{key}")
    if key == LAYER_RESET_KEY:
        return reset_filters(s)
    return s, []  # modal: nothing else leaks to the main layer


def elapsed(started_at, now):
    """Short running time from an RFC 3339 start, or "" when it cannot be known."""
    if not started_at or not now:
        return ""
    try:
        start = datetime.fromisoformat(str(started_at).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return ""
    secs = int(now - start)
    if secs < 60:
        return "<1m"
    mins = secs // 60
    if mins < 60:
        return f"{mins}m"
    hours = mins // 60
    if hours < 24:
        return f"{hours}h {mins % 60}m"
    return f"{hours // 24}d {hours % 24}h"


def _dependents(tasks):
    """id -> ids of tasks that name it as a blocker."""
    out = {t["id"]: [] for t in tasks}
    for t in tasks:
        for b in t["blockers"]:
            if b in out and t["id"] not in out[b]:
                out[b].append(t["id"])
    return out


def _frees_set(task_id, dependents):
    """Distinct tasks that wait on ``task_id`` directly or through a chain."""
    seen, stack = set(), list(dependents.get(task_id, []))
    while stack:
        d = stack.pop()
        if d in seen or d == task_id:
            continue
        seen.add(d)
        stack.extend(dependents.get(d, []))
    return seen


def _frees(task_id, dependents):
    return len(_frees_set(task_id, dependents))


def _rank(t):
    """Order inside Up next, the other groups and every child list: priority, then id."""
    p = t.get("priority")
    return (PRIORITIES.index(p) if p in PRIORITIES else len(PRIORITIES), t["id"])


def _running_rank(t):
    """Longest running first; a task with no readable start goes last."""
    try:
        start = datetime.fromisoformat(str(t.get("started_at")).replace("Z", "+00:00")).timestamp()
        return (0, start, t["id"])
    except ValueError:
        return (1, 0.0, t["id"])


def _sort_key(t):
    return _running_rank(t) if t["state"] == "active" else (0, 0.0) + _rank(t)


def _parents(visible):
    """Each visible task's parent: its deepest visible committed blocker (ties by id), else None.

    Backlog and Proposed rows are flat: they neither nest nor hold children, so a group's
    top-level row count is its chip count."""
    by_id = {t["id"]: t for t in visible}
    depth, parent = {}, {}

    def resolve(tid, path):
        if tid in depth:
            return depth[tid]
        path.add(tid)
        best = None
        for b in () if by_id[tid]["state"] in FLAT_STATES else by_id[tid]["blockers"]:
            if b not in by_id or b in path or by_id[b]["state"] in FLAT_STATES:  # not in view, flat, or a cycle
                continue
            d = resolve(b, path)
            if best is None or d > best[0] or (d == best[0] and b < best[1]):
                best = (d, b)
        path.discard(tid)
        parent[tid] = best[1] if best else None
        depth[tid] = best[0] + 1 if best else 0
        return depth[tid]

    for t in visible:
        resolve(t["id"], set())
    return parent


def outline(s):
    """Visible tasks as ordered groups of nested nodes; empty groups are left out.

    A node is ``{"id", "task", "parent", "also", "frees", "elapsed", "children"}``.
    """
    visible = visible_tasks(s)
    parents = _parents(visible)
    dependents = _dependents(s["tasks"])
    nodes = {}
    for t in visible:
        p = parents[t["id"]]
        nodes[t["id"]] = {
            "id": t["id"],
            "task": t,
            "parent": p,
            "also": [b for b in t["blockers"] if b != p],
            "frees": _frees(t["id"], dependents),
            "elapsed": elapsed(t.get("started_at"), s["clock"]) if t["state"] == "active" else "",
            "children": [],
        }
    roots = {key: [] for key, _ in GROUPS}
    for t in sorted(visible, key=_sort_key):
        n = nodes[t["id"]]
        if n["parent"]:
            nodes[n["parent"]]["children"].append(n)
        else:
            roots[GROUP_OF_STATE[t["state"]]].append(n)
    return [{"key": key, "label": label, "items": roots[key]} for key, label in GROUPS if roots[key]]


def walk(nodes):
    """Nodes depth first, in display order."""
    for n in nodes:
        yield n
        yield from walk(n["children"])


def find_node(groups, task_id):
    return next((n for g in groups for n in walk(g["items"]) if n["id"] == task_id), None)


def outline_ids(s):
    return [n["id"] for g in outline(s) for n in walk(g["items"])]


def _why_not_under(task_id, freed, nodes):
    """Why a freed task is not nested under the selected row: "" when it is."""
    node = nodes.get(freed["id"])
    if node is None:
        return "hidden by filters"
    p = node["parent"]
    while p:
        if p == task_id:
            return ""
        p = nodes[p]["parent"]
    if node["parent"]:
        return f"under {node['parent']}"
    state = freed["state"]
    return "in " + (state if state in FLAT_STATES else dict(GROUPS)[GROUP_OF_STATE[state]].lower())


def freed_line(f):
    """One Frees line: id, state, reason, then the title, so truncation cuts the title last."""
    why = f["why"]
    parts = [f["id"], why if why == "in " + f["state"] else f["state"]]
    if why and why != "in " + f["state"]:
        parts.append(why)
    return " \u00b7 ".join([*parts, f["title"]])


def detail_facts(s):
    """What the selected task waits on and what finishing it frees, from the list alone."""
    task = selected_task(s)
    if task is None:
        return None
    titles = {t["id"]: t["title"] for t in s["tasks"]}
    dependents = _dependents(s["tasks"])
    by_id = {t["id"]: t for t in s["tasks"]}
    nodes = {n["id"]: n for g in outline(s) for n in walk(g["items"])}
    freed = [{"id": i, "title": by_id[i]["title"], "state": by_id[i]["state"]}
             for i in sorted(_frees_set(task["id"], dependents))]
    for f in freed:
        f["why"] = _why_not_under(task["id"], f, nodes)
    return {
        "waits_on": [(b, titles.get(b)) for b in task["blockers"]],
        "freed": freed,
        "frees": len(freed),
        "elapsed": elapsed(task.get("started_at"), s["clock"]) if task["state"] == "active" else "",
    }


def selected_task(s):
    for t in s["tasks"]:
        if t["id"] == s["selected"]:
            return t
    return None


def _notice(s, tone, text):
    s["notice"] = {"tone": tone, "text": text}


def _enqueue(s, op, values, kind):
    for q in s["queue"]:
        if q["op"] == op and q["values"] == values:
            return
    f = s["inflight"]
    if f and f["op"] == op and f["values"] == values and op != OP_SET:
        return
    s["queue"].append({"op": op, "values": values, "kind": kind})


def _pump(s):
    if s["inflight"] is not None or not s["queue"]:
        return []
    nxt = s["queue"].pop(0)
    s["seq"] += 1
    request = {"request_id": f"b-{s['seq']}", "operation_id": nxt["op"], "values": nxt["values"]}
    s["inflight"] = {"request_id": request["request_id"], "op": nxt["op"], "values": nxt["values"], "kind": nxt["kind"]}
    return [request]


def _done(s):
    return s, _pump(s)


def _ready(s):
    return s["phase"] == "ready"


def _enqueue_refresh(s):
    if not _ready(s):
        return
    _enqueue(s, OP_LIST, {}, "list")
    if s["selected"]:
        _enqueue(s, OP_SHOW, {"task": s["selected"]}, "show")


def start(s=None):
    """Begin at the version check. A given board (a seeded fixture or the pane's
    saved state) keeps its values; keys it lacks take their starting value."""
    s = {**new_state(), **copy.deepcopy(s or {})}
    _enqueue(s, OP_VERSION, {}, "version")
    return _done(s)


def refresh(s):
    s = copy.deepcopy(s)
    if s["phase"] in ("read_denied", "experiment_off", "broken", "no_cli"):
        s["phase"], s["message"] = "starting", ""
        _enqueue(s, OP_VERSION, {}, "version")
    else:
        _enqueue_refresh(s)
    return _done(s)


def on_tick(s):
    """Periodic refresh: only while ready and the window is focused (never hidden)."""
    if s["phase"] != "ready" or not s["focused"] or not s["visible"]:
        return s, []
    return refresh(s)


def on_focus(s):
    s = copy.deepcopy(s)
    s["focused"] = True
    return refresh(s)


def on_shown(s):
    s = copy.deepcopy(s)
    s["visible"] = True
    return refresh(s)


def on_hidden(s):
    s = copy.deepcopy(s)
    s["visible"], s["focused"] = False, False
    return s, []


def on_blur(s):
    s = copy.deepcopy(s)
    s["focused"] = False
    return s, []


def _keep_selection_visible(s):
    """After a filter change, never leave the detail on a task the filter hides."""
    ids = outline_ids(s)
    if s["selected"] in ids:
        return s, _pump(s)
    if not ids:
        s["selected"], s["detail"] = "", None
        return s, _pump(s)
    return select(s, ids[0])


def set_query(s, query):
    s = copy.deepcopy(s)
    s["query"] = query
    s["searching"] = True
    return _keep_selection_visible(s)


def end_search(s, clear):
    s = copy.deepcopy(s)
    s["searching"] = False
    if clear:
        s["query"] = ""
    return _keep_selection_visible(s)


def start_search(s):
    s = copy.deepcopy(s)
    s["searching"] = True
    return s, []


def select(s, task_id):
    s = copy.deepcopy(s)
    if s["selected"] != task_id:
        s["selected"] = task_id
        s["detail"], s["detail_error"] = None, ""
        s["edit"] = s["edit"] if s["edit"] and s["edit"]["task"] == task_id else None
        if task_id and _ready(s):
            _enqueue(s, OP_SHOW, {"task": task_id}, "show")
    return _done(s)


def request_priority(s, target):
    """Ask stint to move the selected task, guarded by the priority on screen."""
    s = copy.deepcopy(s)
    task = selected_task(s)
    if task is None:
        _notice(s, "warning", "Select a task first.")
        return _done(s)
    if not _ready(s):
        _notice(s, "warning", "The board is not connected to stint yet.")
        return _done(s)
    if s["write_blocked"]:
        _notice(s, "warning", "Read-only: priority changes were not approved. Press E to ask again.")
        return _done(s)
    edit = s["edit"]
    if edit and edit["state"] in ("sending", "reconciling"):
        _notice(s, "warning", "A priority change is still in progress.")
        return _done(s)
    if edit and edit["state"] == "uncertain":
        _notice(s, "warning", "Last change is unconfirmed. Refreshing before any retry.")
        _enqueue_refresh(s)
        return _done(s)
    shown = shown_priority(task)
    if target == shown:
        _notice(s, "info", f"{task['id']} is already {shown}.")
        return _done(s)
    s["edit"] = {"task": task["id"], "from": shown, "to": target, "state": "sending", "message": ""}
    _notice(s, "info", f"Moving {task['id']} {shown} to {target}...")
    _enqueue(s, OP_SET, {"priority": target, "expected": shown, "task": task["id"]}, "set")
    return _done(s)


def retry(s):
    """Explicit retry of a conflicted or failed change, against the refreshed priority."""
    s2 = copy.deepcopy(s)
    edit = s2["edit"]
    if not edit or edit["state"] not in ("conflict", "failed", "uncertain"):
        _notice(s2, "info", "Nothing to retry.")
        return _done(s2)
    if edit["state"] == "uncertain":
        _enqueue_refresh(s2)
        _notice(s2, "warning", "Verifying the last change before retrying.")
        return _done(s2)
    s2["selected"] = edit["task"]
    task = selected_task(s2)
    if task is None:
        s2["edit"] = None
        _notice(s2, "warning", f"{edit['task']} is no longer on the board.")
        return _done(s2)
    target = edit["to"]
    s2["edit"] = None
    return request_priority(s2, target)


def retry_write(s):
    s = copy.deepcopy(s)
    s["write_blocked"] = False
    _notice(s, "info", "Editing re-enabled. The next change asks for approval again.")
    return _done(s)


def dismiss_notice(s):
    s = copy.deepcopy(s)
    s["notice"] = None
    if s["edit"] and s["edit"]["state"] in ("conflict", "failed"):
        s["edit"] = None
    return s, []


def on_result(s, request_id, ok, data=None, error_code=None, error=None):
    s = copy.deepcopy(s)
    f = s["inflight"]
    if f is None or f["request_id"] != request_id:
        return s, []
    s["inflight"] = None
    kind = f["kind"]
    handler = {"version": _on_version, "list": _on_list, "show": _on_show, "set": _on_set}[kind]
    handler(s, f, ok, data, error_code, error or "")
    return _done(s)


def _read_failed(s, code, error):
    if code == "executable_missing":
        s["phase"], s["message"] = "no_cli", f"stint was not found. {INSTALL_HELP}"
    elif code == "disabled":
        s["phase"], s["message"] = "experiment_off", (
            "Typed CLI operations are an experiment in Plexi and it is off. "
            "Run `plexi experiments enable cli_operations`, restart Plexi, then press Try again.")
    elif code == "approval_timeout":
        s["phase"], s["message"] = "read_denied", (
            "Plexi asked you to approve a stint command and the request was not answered in time. "
            "Press Try again, then approve it in Plexi (Cmd+I).")
    elif code in ("denied", "capability_missing"):
        s["phase"], s["message"] = "read_denied", (
            "Reading tasks was not approved, so the board has nothing to show. "
            "Try again asks once more: approve it in Plexi (Cmd+I).")
    elif code == "executable_mismatch":
        s["phase"], s["message"] = "incompatible", f"The stint executable changed since it was approved. {INSTALL_HELP}"
    else:
        return False
    return True


def _on_version(s, f, ok, data, code, error):
    if not ok:
        if not _read_failed(s, code, error):
            s["phase"], s["message"] = "broken", f"Could not run stint: {code}: {error}"
        return
    m = _VERSION.search(data if isinstance(data, str) else "")
    found = m.group(1) if m else ""
    s["cli_version"] = found
    if found != EXPECTED_STINT:
        s["phase"] = "incompatible"
        s["message"] = (
            f"This board needs stint {EXPECTED_STINT} but found {found or 'an unreadable version'}. {INSTALL_HELP}"
        )
        return
    s["phase"], s["message"] = "ready", ""
    _enqueue_refresh(s)


def _on_list(s, f, ok, data, code, error):
    edit = s["edit"]
    if not ok:
        if _read_failed(s, code, error):
            return
        s["list_error"] = f"Refresh failed ({code}): {error}"
        if edit and edit["state"] == "reconciling":
            edit["state"] = "uncertain"
        return
    tasks = _parse_tasks(data)
    if tasks is None:
        s["list_error"] = "stint list returned something the board cannot read."
        if edit and edit["state"] == "reconciling":
            edit["state"] = "uncertain"
        return
    s["tasks"], s["loaded"], s["list_error"] = tasks, True, ""
    if s["selected"] and selected_task(s) is None:
        s["selected"], s["detail"] = "", None
    if not s["selected"]:
        first = next(iter(outline_ids(s)), "")
        if first:
            s["selected"] = first
            _enqueue(s, OP_SHOW, {"task": first}, "show")
    if edit and edit["state"] in ("reconciling", "uncertain"):
        _reconcile(s, edit)


def _reconcile(s, edit):
    task = next((t for t in s["tasks"] if t["id"] == edit["task"]), None)
    now = shown_priority(task) if task else None
    if now == edit["to"]:
        s["edit"] = None
        _notice(s, "success", f"{edit['task']} is {edit['to']} (confirmed by refresh).")
    elif now == edit["from"]:
        edit["state"] = "failed"
        _notice(s, "warning", f"{edit['task']} is still {edit['from']}: the change was not applied. Press R to retry.")
    else:
        if task is None:
            edit["gone"] = True
        _conflict(s, edit, now)


def _conflict(s, edit, actual):
    edit["state"] = "conflict"
    edit["found"] = actual
    if actual is None and edit.get("gone"):
        text = f"{edit['task']} was removed elsewhere. Your change to {edit['to']} wasn't applied."
    else:
        where = actual or "unset"
        text = (
            f"{edit['task']} was changed elsewhere to {where}. Your change to {edit['to']} "
            f"wasn't applied. Press R to retry {edit['to']}."
        )
    _notice(s, "warning", text)


def _on_show(s, f, ok, data, code, error):
    if f["values"].get("task") != s["selected"]:
        return
    if ok and isinstance(data, dict):
        s["detail"], s["detail_error"] = data, ""
    elif not _read_failed(s, code, error):
        s["detail"], s["detail_error"] = None, f"Could not load details ({code}): {error}"


def _on_set(s, f, ok, data, code, error):
    edit = s["edit"]
    values = f["values"]
    if edit is None or edit["task"] != values["task"]:
        return
    if ok:
        for t in s["tasks"]:
            if t["id"] == edit["task"]:
                t["priority"] = edit["to"]
        s["edit"] = None
        _notice(s, "success", f"{edit['task']} moved {edit['from']} to {edit['to']}.")
        _enqueue_refresh(s)
        return
    if code == "nonzero_exit" and isinstance(data, dict) and data.get("error") == "priority_conflict":
        _conflict(s, edit, data.get("actual_priority"))
        _enqueue_refresh(s)
        return
    if code in WRITE_BLOCKING:
        s["write_blocked"], s["edit"] = True, None
        _notice(s, "warning", "Read-only: priority changes were not approved. Browsing still works. Press E to ask again.")
        return
    if code in UNCERTAIN:
        edit["state"] = "reconciling"
        edit["message"] = error
        _notice(s, "warning", f"No confirmation for {edit['task']} ({code}). Checking its real priority before any retry.")
        _enqueue_refresh(s)
        return
    edit["state"], edit["message"] = "failed", error
    _notice(s, "error", f"{edit['task']} was not changed ({code}): {error} Press R to retry.")
    _enqueue_refresh(s)


def _parse_tasks(data):
    if not isinstance(data, list):
        return None
    out = []
    for item in data:
        if not isinstance(item, dict) or "id" not in item or "title" not in item:
            return None
        prio = item.get("priority")
        out.append({
            "id": str(item["id"]),
            "title": str(item["title"]),
            "priority": prio if prio in PRIORITIES else None,
            "state": str(item.get("state") or ""),
            "size": item.get("size") or "",
            "blocked": bool(item.get("blocked")),
            "blockers": [str(b) for b in item.get("blockers") or []],
            "area": [str(a) for a in item.get("area") or []],
            "started_at": item.get("started_at") or None,
        })
    return out


def dumps(s):
    return json.dumps(s)
