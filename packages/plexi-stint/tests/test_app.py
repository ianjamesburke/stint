"""PluginHarness tests: the real app process speaking the PGAP protocol."""

import json
from pathlib import Path

import pytest

from plexi_sdk.testing import PluginHarness

from app import model

APP = Path(__file__).resolve().parent.parent / "main.py"

TASKS = [
    {"id": "0001", "title": "Alpha thing", "priority": "p1", "state": "ready", "size": "s", "blocked": False, "blockers": []},
    {"id": "0002", "title": "Beta thing", "priority": "p2", "state": "ready", "size": "m", "blocked": False, "blockers": []},
    {"id": "0003", "title": "Gamma", "priority": None, "state": "proposed", "size": "", "blocked": False, "blockers": []},
]
FORBIDDEN = ("executable", "argv", "env", "cwd", "command", "shell", "workspace")


def ops(cmds):
    return [e for e in cmds if e.get("type") == "cli_operation"]


def result(h, request_id, operation_id, **kw):
    h._send({"type": "cli_operation_result", "request_id": request_id, "operation_id": operation_id,
             "ok": kw.pop("ok", True), **kw})


def boot(h, first=None):
    """Drive startup: version, list, show."""
    first = first if first is not None else ops(h.run(1))
    assert [o["operation_id"] for o in first] == [model.OP_VERSION]
    result(h, first[0]["request_id"], model.OP_VERSION, data=f"stint {model.EXPECTED_STINT}\n")
    nxt = ops(h.run(1))
    assert [o["operation_id"] for o in nxt] == [model.OP_LIST]
    result(h, nxt[0]["request_id"], model.OP_LIST, data=TASKS)
    show = ops(h.run(1))
    assert show and show[0]["operation_id"] == model.OP_SHOW and show[0]["values"] == {"task": "0001"}
    result(h, show[0]["request_id"], model.OP_SHOW, data={"id": "0001", "body": "## Why\nBecause", "area": ["cli"]})
    return h.run(1)


@pytest.mark.parametrize("size", [(300, 200), (800, 600), (1200, 800)])
def test_renders_without_overlap_before_and_after_load(size):
    w, hh = size
    with PluginHarness(str(APP), width=w, height=hh) as h:
        first = ops(h.run(1))
        h.assert_no_overlap()
        boot(h, first)
        h.assert_no_overlap()


def test_startup_requests_only_declared_operations_with_no_forbidden_fields():
    with PluginHarness(str(APP)) as h:
        sent = ops(h.run(1))
    assert len(sent) == 1
    assert sent[0]["operation_id"] == "stint.version"
    assert not any(name in sent[0] for name in FORBIDDEN)


def _tree(cmds):
    """The last component tree in a frame, as {node id: node}."""
    tree = [c for c in cmds if c.get("type") == "component_tree"][-1]["tree"]
    return {n["id"]: n for n in tree["nodes"]}


def _of(nodes, kind, ids=None):
    """Data of every node of ``kind`` under ``ids`` (default: the whole tree)."""
    if ids is None:
        return [n["data"] for n in nodes.values() if n["data"]["type"] == kind]
    out = []
    for i in ids:
        data = nodes[i]["data"]
        if data["type"] == kind:
            out.append(data)
        out += _of(nodes, kind, data.get("children", []))
    return out


def test_board_is_an_outline_with_filters_and_the_task_on_the_side():
    with PluginHarness(str(APP)) as h:
        nodes = _tree(boot(h))
    lists = _of(nodes, "select_list")
    assert len(lists) == 1
    assert [g["label"] for g in lists[0]["groups"]] == ["Up next"], "Proposed is off at first and absent"
    assert [(i["key"], i["label"], i["status"]) for i in lists[0]["items"]] == [
        ("0001", "0001 Alpha thing", "success"), ("0002", "0002 Beta thing", "success")]
    assert [b["text"] for b in lists[0]["items"][0]["badges"]] == ["p1", "S"]
    assert not [b for b in _of(nodes, "Button") if b["on_click"].startswith(("filter:", "pfilter:"))], "chips only in the layer"
    assert [b["label"] for b in _of(nodes, "Button") if b["on_click"] == "filters"] == ["Running, Ready, Blocked \u00b7 f filters"]
    detail = _of(nodes, "view_root")[0]["detail"]
    assert [m["text"] for m in _of(nodes, "markdown", detail)] == ["## Why\nBecause"]
    assert "0001 Alpha thing" in [t["text"] for t in _of(nodes, "text", detail)]


def test_a_filter_button_toggles_a_group_and_its_selected_state():
    with PluginHarness(str(APP)) as h:
        boot(h)
        h.ui_action("filters")
        h.ui_action("filter:proposed")
        nodes = _tree(h.run(1))
    assert [g["label"] for g in _of(nodes, "select_list")[0]["groups"]] == ["Up next", "Proposed"]
    assert ("Proposed 1", True) in [(b["label"], b["selected"]) for b in _of(nodes, "Button")]


def test_mouse_priority_button_and_host_selection_use_the_same_path():
    with PluginHarness(str(APP)) as h:
        boot(h)
        h.text_change("select", "0002")
        sent = ops(h.run(1))
        assert sent and sent[0]["operation_id"] == "stint.show" and sent[0]["values"] == {"task": "0002"}
        result(h, sent[0]["request_id"], model.OP_SHOW, data={"id": "0002", "body": "b"})
        h.run(1)
        h.ui_action("prio:p0")
        sent = ops(h.run(1))
        assert sent[0]["values"] == {"priority": "p0", "expected": "p2", "task": "0002"}


def test_conflict_is_explained_and_retry_is_explicit():
    with PluginHarness(str(APP)) as h:
        boot(h)
        h.key("0")
        sent = ops(h.run(1))[0]
        result(h, sent["request_id"], model.OP_SET, ok=False, error_code="nonzero_exit",
               error="exited with status 1", exit_code=1,
               data={"error": "priority_conflict", "id": "0001", "expected_priority": "p1", "actual_priority": "p2"})
        cmds = h.run(1)
        shown = json.dumps(cmds)
        assert "changed elsewhere" in shown and "Retry p0" in shown
        refresh = ops(cmds)
        assert refresh and refresh[0]["operation_id"] == "stint.list"
        assert not any(o["operation_id"] == "stint.set_priority" for o in refresh)


def test_waiting_screens_say_an_approval_may_be_waiting():
    with PluginHarness(str(APP)) as h:
        first = ops(h.run(1))
        assert "Cmd+I" in json.dumps(h.run(1)), "the connecting screen names where the approval is"
        result(h, first[0]["request_id"], model.OP_VERSION, data=f"stint {model.EXPECTED_STINT}\n")
        assert [o["operation_id"] for o in ops(h.run(1))] == [model.OP_LIST]
        assert "Cmd+I" in json.dumps(h.run(1)), "the loading screen names it too"


def test_experiment_off_screen_gives_the_command_not_a_refusal():
    with PluginHarness(str(APP)) as h:
        first = ops(h.run(1))
        result(h, first[0]["request_id"], model.OP_VERSION, ok=False, error_code="disabled",
               error="cli_operations is an experiment.")
        shown = json.dumps(h.run(1))
    assert "experiments enable cli_operations" in shown and "not approved" not in shown


def test_denied_mutation_keeps_the_board_browsable():
    with PluginHarness(str(APP)) as h:
        boot(h)
        h.key("0")
        sent = ops(h.run(1))[0]
        result(h, sent["request_id"], model.OP_SET, ok=False, error_code="denied", error="the approval was denied")
        shown = json.dumps(h.run(1))
        assert "read-only" in shown and "Alpha thing" in shown
        h.key("0")
        assert not any(o["operation_id"] == "stint.set_priority" for o in ops(h.run(1)))
        h.text_change("select", "0002")
        assert ops(h.run(1)), "selection still reads details"


def test_incompatible_version_blocks_with_install_guidance():
    with PluginHarness(str(APP)) as h:
        first = ops(h.run(1))[0]
        result(h, first["request_id"], model.OP_VERSION, data="stint 9.9.9\n")
        shown = json.dumps(h.run(1))
        assert "Incompatible stint version" in shown and "9.9.9" in shown and model.EXPECTED_STINT in shown
        assert not any(o["operation_id"] == "stint.list" for o in ops(h.run(1)))
        h.assert_no_overlap()


def test_search_filters_tasks():
    with PluginHarness(str(APP)) as h:
        boot(h)
        h.key("/")
        h.run(1)
        h.text_change("search", "beta")
        h.text_submit("search-submit")
        shown = json.dumps(h.run(1))
        assert "Beta thing" in shown and "Alpha thing" not in shown
        assert "1 of 3 tasks" in shown
        h.key("/")
        h.run(1)
        h.text_change("search", "gamma")
        h.text_submit("search-submit")
        h.run(1)
        h.text_change("search", "gamma")
        h.text_submit("search-submit")
        kept = json.dumps(h.run(1))
        assert "Beta thing" not in kept and "Nothing matches" in kept and "with Running, Ready and Blocked on." in kept and "Proposed or Backlog (F then P or B)" in kept
        h.key("escape")
        assert "Beta thing" in json.dumps(h.run(1))


def test_timer_sends_nothing_while_focus_is_unknown():
    """Periodic refresh needs a FocusGained event. Until the SDK runtime delivers
    focus events (see the PR gap note), the board must not poll on its own."""
    with PluginHarness(str(APP)) as h:
        boot(h)
        h._send({"type": "timer", "timer_id": str(model.TIMER_REFRESH)})
        assert ops(h.run(1)) == []


def test_runtime_delivers_focus_and_visibility_to_the_board():
    with PluginHarness(str(APP)) as h:
        boot(h)
        h._send({"type": "focus_gained"})
        got = ops(h.run(1))
        assert [o["operation_id"] for o in got] == ["stint.list"]
        result(h, got[0]["request_id"], model.OP_LIST, data=TASKS)
        show = [o for o in ops(h.run(1)) if o["operation_id"] == "stint.show"]
        if show:
            result(h, show[0]["request_id"], model.OP_SHOW, data={"id": "0001", "body": "b"})
        h.run(1)
        h._send({"type": "pane_hidden"})
        assert "cancel_timer" in json.dumps(h.run(1))
        h._send({"type": "timer", "timer_id": str(model.TIMER_REFRESH)})
        assert ops(h.run(1)) == []
        h._send({"type": "pane_shown"})
        cmds = h.run(1)
        assert "set_timer" in json.dumps(cmds) and ops(cmds)[0]["operation_id"] == "stint.list"


def _chips(cmds):
    return [(b["label"], b["selected"]) for b in _of(_tree(cmds), "Button") if b["on_click"].startswith("filter:")]


def _pchips(cmds):
    return [(b["label"], b["selected"]) for b in _of(_tree(cmds), "Button") if b["on_click"].startswith("pfilter:")]


def test_filter_layer_toggles_states_and_priorities_by_key_and_leaves_with_escape():
    with PluginHarness(str(APP)) as h:
        boot(h)
        h.key("p")
        h.key("b")
        assert not _chips(h.run(1)) and "Proposed" not in json.dumps(_of(_tree(h.run(1)), "select_list")), "p and b do nothing in the main layer"
        h.key("f")
        assert "Filter keys are on" in json.dumps(h.run(1))
        h.key("p")
        h.key("b")
        chips = _chips(h.run(1))
        assert ("Proposed 1", True) in chips and ("Backlog 0", True) in chips
        h.key("1")
        assert ("p1 1", True) in _pchips(h.run(1))
        h.key("escape")
        shown = json.dumps(h.run(1))
        assert "Filter keys are on" not in shown and "p1 \\u00b7 f filters" in shown, "closed again, summary names p1"


def test_clicking_the_summary_opens_and_closes_the_layer():
    with PluginHarness(str(APP)) as h:
        boot(h)
        h.ui_action("filters")
        assert "Filter keys are on" in json.dumps(h.run(1))
        h.ui_action("filters")
        assert "Filter keys are on" not in json.dumps(h.run(1))


def test_search_field_exists_only_while_searching():
    with PluginHarness(str(APP)) as h:
        boot(h)
        assert not _of(_tree(h.run(1)), "TextInput")
        h.key("/")
        assert _of(_tree(h.run(1)), "TextInput")
        h.text_change("search", "beta")
        h.text_submit("search-submit")
        shown = json.dumps(h.run(1))
        assert not _of(_tree(h.run(1)), "TextInput") and 'Filter \\"beta\\"' in shown


def test_no_refresh_action_and_no_accent_priority_badges():
    with PluginHarness(str(APP)) as h:
        nodes = _tree(boot(h))
    root = _of(nodes, "view_root")[0]
    assert not root.get("actions"), "refresh is the r key, the timer and refocus"
    assert "Refresh" not in json.dumps(nodes)
    row_tones = {b["text"]: b["color"] for i in _of(nodes, "select_list")[0]["items"] for b in i["badges"] if b["text"].startswith("p")}
    assert row_tones == {"p1": "warning", "p2": "neutral"}


def test_footer_lists_the_keys_for_the_current_layer():
    with PluginHarness(str(APP)) as h:
        boot(h)
        entries = lambda: [(e["keys"][0], e["description"]) for n in _tree(h.run(1)).values()
                           for e in (n["data"].get("entries") or []) if n["data"].get("type") == "FooterKeys"]
        assert ("f", "filters") in entries()
        h.key("f")
        assert ("c", "reset") in entries()
        h.key("escape")
        h.key("/")
        assert ("Enter", "keep") in entries()
