"""Board model rules: pure state in, (state, requests) out. No host, no stint."""

from app import model

TASKS = [
    {"id": "0001", "title": "Alpha thing", "priority": "p1", "state": "ready", "size": "s", "blocked": False, "blockers": []},
    {"id": "0002", "title": "Beta thing", "priority": "p2", "state": "ready", "size": "m", "blocked": False, "blockers": []},
    {"id": "0003", "title": "Gamma", "priority": None, "state": "proposed", "size": "", "blocked": False, "blockers": []},
]


class Board:
    """Drives the model like the app does and records every request it emits."""

    def __init__(self):
        self.s, self.sent = model.start()

    def apply(self, result):
        self.s, reqs = result
        self.sent += reqs
        return reqs

    def reply(self, ok=True, data=None, code=None, error=None):
        req = self.s["inflight"]
        assert req is not None, "nothing in flight"
        return self.apply(model.on_result(self.s, req["request_id"], ok, data, code, error))

    def drain(self, replies):
        """Answer each in-flight request from {op: reply-kwargs}."""
        while self.s["inflight"]:
            op = self.s["inflight"]["op"]
            self.reply(**replies[op])

    def ready(self, tasks=TASKS):
        self.drain({
            model.OP_VERSION: dict(data=f"stint {model.EXPECTED_STINT}\n"),
            model.OP_LIST: dict(data=[dict(t) for t in tasks]),
            model.OP_SHOW: dict(data={"body": "## Why\nbody", "area": ["cli"]}),
        })
        return self

    def ops(self):
        return [(r["operation_id"], r["values"]) for r in self.sent]


def test_start_checks_version_first_then_lists_and_shows_first_task():
    b = Board()
    assert b.ops() == [(model.OP_VERSION, {})]
    b.ready()
    assert b.ops() == [
        (model.OP_VERSION, {}),
        (model.OP_LIST, {}),
        (model.OP_SHOW, {"task": "0001"}),
    ]
    assert b.s["phase"] == "ready" and b.s["selected"] == "0001"
    assert b.s["detail"]["area"] == ["cli"]


def test_only_one_request_in_flight_and_queue_drains_in_order():
    b = Board()
    assert b.s["inflight"]["op"] == model.OP_VERSION
    assert b.s["queue"] == []
    b.ready()
    assert b.s["inflight"] is None and b.s["queue"] == []


def test_version_mismatch_blocks_everything_with_install_guidance():
    b = Board()
    b.reply(data="stint 0.0.1\n")
    assert b.s["phase"] == "incompatible"
    assert "0.0.1" in b.s["message"] and model.EXPECTED_STINT in b.s["message"]
    assert "README" in b.s["message"]
    assert [o for o, _ in b.ops()] == [model.OP_VERSION]
    assert model.on_tick(b.s)[1] == []


def test_unreadable_version_is_incompatible_not_ready():
    b = Board()
    b.reply(data="garbage")
    assert b.s["phase"] == "incompatible"


def test_missing_cli_and_denied_read_are_distinct_phases():
    b = Board()
    b.reply(ok=False, code="executable_missing", error="not found")
    assert b.s["phase"] == "no_cli"
    b = Board()
    b.reply(ok=False, code="denied", error="no")
    assert b.s["phase"] == "read_denied"
    b.apply(model.refresh(b.s))
    assert b.s["inflight"]["op"] == model.OP_VERSION, "try again restarts at the version check"


def test_experiment_off_is_its_own_phase_and_names_the_fix():
    b = Board()
    b.reply(ok=False, code="disabled", error="cli_operations is an experiment. Turn it on with: plexi experiments enable cli_operations")
    assert b.s["phase"] == "experiment_off", "an experiment that is off is not a refused approval"
    assert "not approved" not in b.s["message"]
    assert "experiments enable cli_operations" in b.s["message"] and "restart" in b.s["message"]
    b.apply(model.refresh(b.s))
    assert b.s["phase"] == "starting" and b.s["inflight"]["op"] == model.OP_VERSION


def test_an_unanswered_approval_is_not_reported_as_a_broken_stint():
    b = Board()
    b.reply(ok=False, code="approval_timeout", error="no decision was made in time")
    assert b.s["phase"] == "read_denied"
    assert "Cmd+I" in b.s["message"] and "in time" in b.s["message"]
    b.apply(model.refresh(b.s))
    assert b.s["inflight"]["op"] == model.OP_VERSION


def test_denied_read_says_how_to_be_asked_again():
    b = Board()
    b.reply(ok=False, code="denied", error="no")
    assert b.s["phase"] == "read_denied"
    assert "Try again" in b.s["message"] and "Cmd+I" in b.s["message"]


def test_priority_request_is_guarded_by_the_displayed_priority():
    b = Board().ready()
    b.apply(model.request_priority(b.s, "p0"))
    assert b.ops()[-1] == (model.OP_SET, {"priority": "p0", "expected": "p1", "task": "0001"})
    # UI does not claim success before stint answers
    assert model.selected_task(b.s)["priority"] == "p1"
    assert b.s["edit"]["state"] == "sending"


def test_unset_task_sends_unset_as_the_expected_value():
    b = Board().ready()
    b.apply(model.select(b.s, "0003"))
    b.drain({model.OP_SHOW: dict(data={"body": ""})})
    b.apply(model.request_priority(b.s, "p3"))
    assert b.ops()[-1] == (model.OP_SET, {"priority": "p3", "expected": "unset", "task": "0003"})


def test_success_confirms_only_after_stint_reports_it_then_refreshes():
    b = Board().ready()
    b.apply(model.request_priority(b.s, "p0"))
    b.reply(data={"updated": "0001", "priority": "p0"})
    assert model.selected_task(b.s)["priority"] == "p0"
    assert b.s["edit"] is None
    assert b.s["notice"]["tone"] == "success"
    assert (model.OP_LIST, {}) in b.ops()[-2:]


def test_same_priority_and_second_change_while_sending_send_nothing():
    b = Board().ready()
    n = len(b.sent)
    b.apply(model.request_priority(b.s, "p1"))
    assert len(b.sent) == n
    b.apply(model.request_priority(b.s, "p0"))
    n = len(b.sent)
    b.apply(model.request_priority(b.s, "p3"))
    assert len(b.sent) == n and b.s["edit"]["to"] == "p0"


CONFLICT = {"error": "priority_conflict", "id": "0001", "expected_priority": "p1", "actual_priority": "p2"}


def test_conflict_keeps_the_newer_value_and_retry_is_explicit():
    b = Board().ready()
    b.apply(model.request_priority(b.s, "p0"))
    b.reply(ok=False, data=CONFLICT, code="nonzero_exit", error="exited with status 1")
    assert b.s["edit"]["state"] == "conflict"
    assert b.s["notice"]["text"] == "0001 was changed elsewhere to p2. Your change to p0 wasn't applied. Press R to retry p0."
    sets = [o for o in b.ops() if o[0] == model.OP_SET]
    assert len(sets) == 1, "no automatic retry"
    # the refresh that follows shows the newer value
    other = [dict(t) for t in TASKS]
    other[0]["priority"] = "p2"
    b.drain({model.OP_LIST: dict(data=other), model.OP_SHOW: dict(data={"body": ""})})
    assert model.selected_task(b.s)["priority"] == "p2"
    assert b.s["edit"]["state"] == "conflict"
    b.apply(model.retry(b.s))
    assert b.ops()[-1] == (model.OP_SET, {"priority": "p0", "expected": "p2", "task": "0001"})
    b.reply(data={"updated": "0001", "priority": "p0"})
    assert b.s["edit"] is None


def test_conflict_with_unset_actual_priority_uses_unset_for_retry():
    b = Board().ready()
    b.apply(model.request_priority(b.s, "p0"))
    c = dict(CONFLICT, actual_priority=None)
    b.reply(ok=False, data=c, code="nonzero_exit", error="exit 1")
    other = [dict(t) for t in TASKS]
    other[0]["priority"] = None
    b.drain({model.OP_LIST: dict(data=other), model.OP_SHOW: dict(data={"body": ""})})
    b.apply(model.retry(b.s))
    assert b.ops()[-1][1]["expected"] == "unset"


def test_denied_mutation_goes_read_only_but_browsing_still_works():
    b = Board().ready()
    b.apply(model.request_priority(b.s, "p0"))
    b.reply(ok=False, code="denied", error="the approval was denied")
    assert b.s["write_blocked"] and b.s["edit"] is None and b.s["phase"] == "ready"
    n = len(b.sent)
    b.apply(model.request_priority(b.s, "p0"))
    assert len(b.sent) == n, "no request while read-only"
    b.apply(model.select(b.s, "0002"))
    b.apply(model.refresh(b.s))
    assert [o for o, _ in b.ops()[n:]][-1] in (model.OP_LIST, model.OP_SHOW)
    b.apply(model.retry_write(b.s))
    b.apply(model.request_priority(b.s, "p0"))
    b.drain({model.OP_LIST: dict(data=[dict(t) for t in TASKS]), model.OP_SHOW: dict(data={"body": ""}),
             model.OP_SET: dict(data={"updated": "0002", "priority": "p0"})})
    assert (model.OP_SET, {"priority": "p0", "expected": "p2", "task": "0002"}) in b.ops()


def test_timeout_is_uncertain_and_reconciled_before_any_retry_applied_case():
    b = Board().ready()
    b.apply(model.request_priority(b.s, "p0"))
    b.reply(ok=False, code="timeout", error="exceeded 10000 ms")
    assert b.s["edit"]["state"] == "reconciling"
    assert "Checking its real priority" in b.s["notice"]["text"]
    n = len(b.sent)
    b.apply(model.request_priority(b.s, "p3"))
    assert [o for o in b.ops()[n:] if o[0] == model.OP_SET] == [], "no retry while unconfirmed"
    landed = [dict(t) for t in TASKS]
    landed[0]["priority"] = "p0"
    b.drain({model.OP_LIST: dict(data=landed), model.OP_SHOW: dict(data={"body": ""})})
    assert b.s["edit"] is None
    assert "confirmed by refresh" in b.s["notice"]["text"]


def test_timeout_reconciles_to_not_applied_and_allows_explicit_retry():
    b = Board().ready()
    b.apply(model.request_priority(b.s, "p0"))
    b.reply(ok=False, code="timeout", error="exceeded")
    b.drain({model.OP_LIST: dict(data=[dict(t) for t in TASKS]), model.OP_SHOW: dict(data={"body": ""})})
    assert b.s["edit"]["state"] == "failed"
    assert "not applied" in b.s["notice"]["text"]
    b.apply(model.retry(b.s))
    assert b.ops()[-1] == (model.OP_SET, {"priority": "p0", "expected": "p1", "task": "0001"})


def test_timeout_then_unverifiable_refresh_stays_uncertain():
    b = Board().ready()
    b.apply(model.request_priority(b.s, "p0"))
    b.reply(ok=False, code="timeout", error="exceeded")
    b.reply(ok=False, code="timeout", error="exceeded")
    assert b.s["edit"]["state"] == "uncertain"
    assert b.s["list_error"]
    n = len(b.sent)
    b.apply(model.retry(b.s))
    assert [o for o in b.ops()[n:] if o[0] == model.OP_SET] == []
    assert b.ops()[-1][0] in (model.OP_LIST, model.OP_SHOW)


def test_pre_launch_failure_says_nothing_changed_and_allows_retry():
    b = Board().ready()
    b.apply(model.request_priority(b.s, "p0"))
    b.reply(ok=False, code="approval_timeout", error="no decision")
    assert b.s["edit"]["state"] == "failed"
    assert "was not changed" in b.s["notice"]["text"]
    assert not b.s["write_blocked"]


def test_tick_and_focus_refresh_but_do_not_pile_up():
    b = Board().ready()
    b.apply(model.on_focus(b.s))
    b.apply(model.on_tick(b.s))
    b.apply(model.on_tick(b.s))
    lists = [o for o in b.ops() if o[0] == model.OP_LIST]
    assert len(lists) == 2, "one startup list plus one in-flight refresh; duplicates are collapsed"
    b.drain({model.OP_LIST: dict(data=[dict(t) for t in TASKS]), model.OP_SHOW: dict(data={"body": ""})})
    b.apply(model.on_focus(b.s))
    assert b.s["inflight"]["op"] == model.OP_LIST


def test_agent_change_appears_after_refresh_and_stale_results_are_ignored():
    b = Board().ready()
    b.apply(model.refresh(b.s))
    moved = [dict(t) for t in TASKS]
    moved[1]["priority"] = "p0"
    b.reply(data=moved)
    assert next(t for t in b.s["tasks"] if t["id"] == "0002")["priority"] == "p0"
    assert model.on_result(b.s, "b-999", True, [], None, None)[1] == []


def test_selected_task_disappearing_reselects():
    b = Board().ready()
    b.apply(model.refresh(b.s))
    b.reply(data=[dict(TASKS[1])])
    assert b.s["selected"] == "0002"


def test_unreadable_list_output_is_reported_not_swallowed():
    b = Board().ready()
    b.apply(model.refresh(b.s))
    b.reply(data={"not": "a list"})
    assert "cannot read" in b.s["list_error"]


def test_periodic_refresh_is_slow_and_only_while_focused():
    assert model.REFRESH_MS >= 30000
    b = Board().ready()
    n = len(b.sent)
    b.apply(model.on_tick(b.s))
    assert len(b.sent) == n, "focus is unknown until a FocusGained event: no periodic refresh"
    b.apply(model.on_focus(b.s))
    b.drain({model.OP_LIST: dict(data=[dict(t) for t in TASKS]), model.OP_SHOW: dict(data={"body": ""})})
    b.apply(model.on_blur(b.s))
    n = len(b.sent)
    b.apply(model.on_tick(b.s))
    assert len(b.sent) == n, "never refresh while unfocused"
    b.apply(model.on_focus(b.s))
    assert b.ops()[-1][0] == model.OP_LIST, "refocus refreshes immediately"
    b.drain({model.OP_LIST: dict(data=[dict(t) for t in TASKS]), model.OP_SHOW: dict(data={"body": ""})})
    b.apply(model.on_tick(b.s))
    assert b.s["inflight"]["op"] == model.OP_LIST


def test_every_mutation_outcome_triggers_a_refresh():
    for reply in (dict(data={"updated": "0001", "priority": "p0"}),
                  dict(ok=False, data=CONFLICT, code="nonzero_exit", error="x"),
                  dict(ok=False, code="approval_timeout", error="x")):
        b = Board().ready()
        b.apply(model.request_priority(b.s, "p0"))
        b.reply(**reply)
        assert b.s["inflight"] and b.s["inflight"]["op"] == model.OP_LIST


def test_task_removed_elsewhere_gets_its_own_wording():
    b = Board().ready()
    b.apply(model.request_priority(b.s, "p0"))
    b.reply(ok=False, code="timeout", error="x")
    b.drain({model.OP_LIST: dict(data=[dict(t) for t in TASKS[1:]]), model.OP_SHOW: dict(data={"body": ""})})
    assert "was removed elsewhere" in b.s["notice"]["text"]


def test_hidden_pane_never_polls_and_return_refreshes():
    b = Board().ready()
    b.apply(model.on_focus(b.s))
    b.drain({model.OP_LIST: dict(data=[dict(t) for t in TASKS]), model.OP_SHOW: dict(data={"body": ""})})
    b.apply(model.on_hidden(b.s))
    n = len(b.sent)
    b.apply(model.on_tick(b.s))
    assert len(b.sent) == n and not b.s["focused"]
    b.apply(model.on_shown(b.s))
    assert b.ops()[-1][0] == model.OP_LIST, "return to visible refreshes"
    b.drain({model.OP_LIST: dict(data=[dict(t) for t in TASKS]), model.OP_SHOW: dict(data={"body": ""})})
    b.apply(model.on_tick(b.s))
    assert b.s["inflight"] is None, "shown alone does not imply focus"


# ── Outline rules (stint 0023) ────────────────────────────────────────────────

import copy
import itertools
from datetime import datetime, timezone

import pytest


def _t(id, state, priority=None, size="", blockers=(), started_at=None, area=(), title=None):
    return {"id": id, "title": title or f"Task {id}", "priority": priority, "state": state, "size": size,
            "blocked": bool(blockers), "blockers": list(blockers), "started_at": started_at, "area": list(area)}


# A three-deep chain 0103 <- 0104 <- 0105, a task with two blockers (0108), work
# waiting on something outside the list (0109), two running tasks started at
# different times, and proposed and backlog tasks.
OUTLINE_TASKS = [
    _t("0102", "active", "p2", "s", started_at="2026-12-03T12:00:00Z"),
    _t("0101", "active", "p1", "m", started_at="2026-12-03T10:00:00Z", area=["host/ui"]),
    _t("0113", "ready"),
    _t("0103", "ready", "p2", "l"),
    _t("0107", "ready", "p1"),
    _t("0106", "ready", "p1", "s"),
    _t("0104", "blocked", "p2", blockers=["0103"]),
    _t("0105", "blocked", "p3", blockers=["0104"]),
    _t("0108", "blocked", "p2", blockers=["0106", "0104"]),
    _t("0109", "blocked", "p1", blockers=["../plexi:1175"]),
    _t("0110", "proposed"),
    _t("0111", "backlog", "p4", blockers=["0103"]),
    _t("0112", "backlog", "p4"),
]
NOW = datetime(2026, 12, 3, 14, 30, tzinfo=timezone.utc).timestamp()


def board(filters=None, query=""):
    b = Board()
    b.drain({
        model.OP_VERSION: dict(data=f"stint {model.EXPECTED_STINT}\n"),
        model.OP_LIST: dict(data=[dict(t) for t in OUTLINE_TASKS]),
        model.OP_SHOW: dict(data={"body": "body"}),
    })
    s = model.set_clock(b.s, NOW)
    if filters is not None:
        s["filters"] = {f: f in filters for f in model.FILTERS}
    s["query"] = query
    b.s = s
    return b


def shape(groups):
    """Groups as (key, [nested ids]) for compact assertions."""
    def node(n):
        return (n["id"], [node(c) for c in n["children"]]) if n["children"] else n["id"]
    return [(g["key"], [node(n) for n in g["items"]]) for g in groups]


def test_default_outline_groups_running_first_then_up_next_then_waiting():
    b = board()
    assert shape(model.outline(b.s)) == [
        ("running", ["0101", "0102"]),
        ("next", ["0106", "0107", ("0103", [("0104", ["0108", "0105"])]), "0113"]),
        ("waiting", ["0109"]),
    ]


def test_running_is_longest_running_first_and_unknown_start_goes_last():
    tasks = [_t("1", "active", started_at=None), _t("2", "active", started_at="2026-12-03T13:00:00Z"),
             _t("3", "active", started_at="2026-12-01T00:00:00Z")]
    b = Board().ready(tasks)
    assert shape(model.outline(b.s)) == [("running", ["3", "2", "1"])]


def test_up_next_orders_by_priority_then_id_with_unset_last():
    b = board(filters={"ready"})
    assert shape(model.outline(b.s)) == [("next", ["0106", "0107", "0103", "0113"])]


def test_group_labels_are_short_and_fixed():
    b = board(filters=set(model.FILTERS))
    assert [(g["key"], g["label"]) for g in model.outline(b.s)] == [
        ("running", "Running"), ("next", "Up next"), ("waiting", "Waiting on work outside this list"),
        ("proposed", "Proposed"), ("backlog", "Backlog"),
    ]


def test_task_with_several_blockers_sits_under_the_deepest_and_names_the_others():
    b = board()
    node = model.find_node(model.outline(b.s), "0108")
    assert node["parent"] == "0104", "0104 is two deep, 0106 is a root"
    assert node["also"] == ["0106"]
    assert model.find_node(model.outline(b.s), "0105")["also"] == []


def test_a_blocker_outside_the_view_is_still_named():
    b = board(filters={"blocked"})
    groups = model.outline(b.s)
    assert shape(groups) == [("waiting", ["0109", ("0104", ["0108", "0105"])])], "children and groups: priority, then id"
    assert model.find_node(groups, "0108")["also"] == ["0106"]


def test_frees_counts_every_task_waiting_through_a_chain():
    b = board()
    frees = {t: model.find_node(model.outline(b.s), t)["frees"] for t in ("0103", "0104", "0105", "0106", "0101")}
    # 0103 frees 0104, 0105, 0108 and the backlog task 0111 even while Backlog is hidden
    assert frees == {"0103": 4, "0104": 2, "0105": 0, "0106": 1, "0101": 0}


def test_frees_survives_a_dependency_cycle():
    tasks = [_t("1", "blocked", blockers=["2"]), _t("2", "blocked", blockers=["1"])]
    b = Board().ready(tasks)
    groups = model.outline(b.s)
    assert sorted(n["id"] for g in groups for n in model.walk(g["items"])) == ["1", "2"]
    assert model.find_node(groups, "1")["frees"] == 1


def test_elapsed_comes_from_started_at_and_the_injected_clock():
    b = board()
    groups = model.outline(b.s)
    assert model.find_node(groups, "0101")["elapsed"] == "4h 30m"
    assert model.find_node(groups, "0102")["elapsed"] == "2h 30m"
    assert model.find_node(groups, "0103")["elapsed"] == "", "only running tasks show elapsed"


@pytest.mark.parametrize("seconds, text", [
    (-30, "<1m"), (0, "<1m"), (59, "<1m"), (60, "1m"), (59 * 60, "59m"), (3600, "1h 0m"),
    (26 * 3600 + 5 * 60, "1d 2h"), (9 * 86400, "9d 0h"),
])
def test_elapsed_format(seconds, text):
    started = datetime.fromtimestamp(NOW - seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert model.elapsed(started, NOW) == text


def test_elapsed_without_a_readable_start_or_clock_is_blank():
    assert model.elapsed(None, NOW) == ""
    assert model.elapsed("yesterday", NOW) == ""
    assert model.elapsed("2026-12-03T10:00:00Z", 0) == ""


def test_proposed_and_backlog_are_off_at_first_and_absent_until_on():
    b = board()
    assert {f for f, on in b.s["filters"].items() if on} == {"running", "ready", "blocked"}
    keys = [g["key"] for g in model.outline(b.s)]
    assert "proposed" not in keys and "backlog" not in keys
    b.apply(model.toggle_filter(b.s, "backlog"))
    groups = model.outline(b.s)
    assert ("backlog", ["0111", "0112"]) in shape(groups)
    node = model.find_node(groups, "0111")
    assert node["parent"] is None, "a backlog task never nests under committed work"
    assert node["also"] == ["0103"], "it names that blocker in its badge instead"


def test_turning_backlog_and_proposed_on_only_adds_groups_at_the_bottom():
    b = board()
    before = shape(model.outline(b.s))
    for on in ({"running", "ready", "blocked", "backlog"}, {"running", "ready", "blocked", "proposed"}, set(model.FILTERS)):
        b2 = board(filters=on)
        after = shape(model.outline(b2.s))
        assert after[: len(before)] == before, "Running, Up next and Waiting are untouched"
        assert [g[0] for g in after[len(before):]] == [k for k in ("proposed", "backlog") if k in on]
    assert model.outline(board(filters=set(model.FILTERS)).s)[:3] == model.outline(b.s), "nodes too, badges included"


def test_backlog_and_proposed_rows_are_flat_and_name_every_blocker():
    tasks = [_t("1", "ready"), _t("2", "backlog", blockers=["1"]), _t("3", "backlog", blockers=["2"]),
             _t("4", "backlog", blockers=["1", "2"]), _t("5", "proposed", blockers=["3"]),
             _t("6", "proposed"), _t("7", "proposed", blockers=["6", "2"]), _t("8", "blocked", blockers=["2"])]
    b = Board().ready(tasks)
    b.s["filters"] = {f: True for f in model.FILTERS}
    groups = model.outline(b.s)
    assert shape(groups) == [
        ("next", ["1"]),
        ("waiting", ["8"]),
        ("proposed", ["5", "6", "7"]),
        ("backlog", ["2", "3", "4"]),
    ]
    by = {n["id"]: n for g in groups for n in model.walk(g["items"])}
    assert all(by[i]["parent"] is None for i in "234567")
    assert by["2"]["also"] == ["1"] and by["3"]["also"] == ["2"] and by["4"]["also"] == ["1", "2"]
    assert by["5"]["also"] == ["3"] and by["7"]["also"] == ["6", "2"]
    assert by["8"]["parent"] is None and by["8"]["also"] == ["2"], "committed never nests under backlog"


@pytest.mark.parametrize("on", [set(c) for r in range(len(model.FILTERS) + 1) for c in itertools.combinations(model.FILTERS, r)],
                         ids=lambda on: "+".join(sorted(on)) or "none")
def test_group_header_counts_equal_the_chip_counts(on):
    tasks = [_t("1", "active"), _t("2", "active"), _t("3", "ready"), _t("4", "blocked", blockers=["3"]),
             _t("5", "backlog", blockers=["6"]), _t("6", "backlog", blockers=["7"]), _t("7", "backlog"),
             _t("8", "backlog", blockers=["5", "7"]), _t("9", "proposed"), _t("10", "proposed", blockers=["9"]),
             _t("11", "proposed", blockers=["5"])]
    b = Board().ready(tasks)
    b.s["filters"] = {f: f in on for f in model.FILTERS}
    chips = model.filter_counts(b.s)
    tops = {g["key"]: len(g["items"]) for g in model.outline(b.s)}
    for key, name in (("running", "running"), ("proposed", "proposed"), ("backlog", "backlog")):
        assert tops.get(key, 0) == (chips[name] if name in on else 0), key


def test_counts_follow_the_text_filter_but_not_the_state_filters():
    b = board(filters=set())
    assert model.filter_counts(b.s) == {"running": 2, "ready": 4, "blocked": 4, "proposed": 1, "backlog": 2}
    b.s["query"] = "0104"
    assert model.filter_counts(b.s) == {"running": 0, "ready": 0, "blocked": 1, "proposed": 0, "backlog": 0}


def test_text_filter_matches_id_title_and_area():
    b = board(query="host/")
    assert shape(model.outline(b.s)) == [("running", ["0101"])]
    b.s["query"] = "TASK 0109"
    assert shape(model.outline(b.s)) == [("waiting", ["0109"])]


def test_empty_result_has_no_groups():
    assert model.outline(board(filters=set()).s) == []
    assert model.outline(board(query="zzz").s) == []


STATE_OF = {"running": "active", "ready": "ready", "blocked": "blocked", "proposed": "proposed", "backlog": "backlog"}


@pytest.mark.parametrize("on", [set(c) for n in range(6) for c in itertools.combinations(model.FILTERS, n)],
                         ids=lambda on: "+".join(sorted(on)) or "none")
@pytest.mark.parametrize("query", ["", "task 01", "host", "zzz"])
def test_every_filter_combination_shows_each_matching_task_once_in_a_nonempty_group(on, query):
    b = board(filters=on, query=query)
    groups = model.outline(b.s)
    shown = [n for g in groups for n in model.walk(g["items"])]
    expected = {t["id"] for t in OUTLINE_TASKS if STATE_OF_INV[t["state"]] in on and model.matches(t, query)}
    assert sorted(n["id"] for n in shown) == sorted(expected)
    assert all(g["items"] for g in groups), "never an empty group"
    for n in shown:
        task = next(t for t in OUTLINE_TASKS if t["id"] == n["id"])
        if n["parent"]:
            assert n["parent"] in task["blockers"] and n["parent"] in expected
            assert POOL[STATE_OF_INV[task["state"]]] == POOL[STATE_OF_INV[by_id[n["parent"]]["state"]]]
        else:
            same = {b for b in task["blockers"] if b in expected and POOL[STATE_OF_INV[by_id[b]["state"]]] == POOL[STATE_OF_INV[task["state"]]]}
            assert not same, "a task with a visible blocker in its own pool is never a root"


STATE_OF_INV = {v: k for k, v in STATE_OF.items()}
POOL = {"running": "committed", "ready": "committed", "blocked": "committed", "proposed": "proposed", "backlog": "backlog"}
by_id = {t["id"]: t for t in OUTLINE_TASKS}


def test_toggling_a_filter_that_hides_the_selection_moves_it_to_the_first_row():
    b = board()
    b.apply(model.select(b.s, "0106"))
    b.apply(model.toggle_filter(b.s, "ready"))
    assert b.s["selected"] == "0101"
    assert b.s["filters"]["ready"] is False
    b.apply(model.toggle_filter(b.s, "running"))
    b.apply(model.toggle_filter(b.s, "blocked"))
    assert b.s["selected"] == "" and b.s["detail"] is None


def test_unknown_filter_is_refused():
    with pytest.raises(KeyError):
        model.toggle_filter(board().s, "done")


def test_list_rows_keep_area_and_started_at():
    b = board()
    t = next(t for t in b.s["tasks"] if t["id"] == "0101")
    assert t["area"] == ["host/ui"] and t["started_at"] == "2026-12-03T10:00:00Z"


def test_first_load_selects_the_first_row_of_the_outline():
    assert board().s["selected"] == "0101"


def test_detail_facts_name_blockers_and_what_finishing_frees():
    b = board()
    b.apply(model.select(b.s, "0104"))
    facts = model.detail_facts(b.s)
    assert facts["waits_on"] == [("0103", "Task 0103")]
    assert [f["id"] for f in facts["freed"]] == ["0105", "0108"]
    assert facts["frees"] == 2 == len(facts["freed"])
    b.apply(model.select(b.s, "0109"))
    assert model.detail_facts(b.s)["waits_on"] == [("../plexi:1175", None)]


def freed(b, task_id):
    b.apply(model.select(b.s, task_id))
    return {f["id"]: f for f in model.detail_facts(b.s)["freed"]}


def test_frees_lists_every_freed_task_with_state_and_why_it_is_not_under_the_row():
    b = board()
    got = freed(b, "0103")
    assert list(got) == ["0104", "0105", "0108", "0111"], "sorted by id, transitive, the count's own set"
    assert model.detail_facts(b.s)["frees"] == 4
    assert got["0104"]["why"] == "" and got["0105"]["why"] == "" and got["0108"]["why"] == "", "nested under this row"
    assert got["0111"] == {"id": "0111", "title": "Task 0111", "state": "backlog", "why": "hidden by filters"}
    b = board(filters=set(model.FILTERS))
    assert freed(b, "0103")["0111"]["why"] == "in backlog"


def test_frees_says_under_another_task_when_it_nests_elsewhere():
    # 0108 waits on 0106 and 0104; it nests under 0104 (0106 is a sibling root).
    b = board()
    got = freed(b, "0106")
    assert got["0108"]["why"] == "under 0104"


def test_frees_why_for_a_task_filtered_out_by_text_or_priority():
    b = board(query="0104")
    assert freed(b, "0104")["0105"]["why"] == "hidden by filters"
    b = board()
    b.s["priorities"]["p2"] = True
    assert freed(b, "0103")["0105"]["why"] == "hidden by filters"


def test_text_query_matches_priority():
    b = board(filters=set(model.FILTERS))
    for p in ("p1", "P4"):
        b.s["query"] = p
        got = model.visible_tasks(b.s)
        assert got and all(p.lower() in (t["priority"] or "") or p.lower() in t["id"] + t["title"].lower() for t in got)
    b.s["query"] = "p4"
    assert {t["id"] for t in model.visible_tasks(b.s)} == {"0111", "0112"}


def test_filter_summary_is_one_line_naming_states_priorities_and_the_key():
    b = board()
    assert model.filter_summary(b.s) == "Running, Ready, Blocked \u00b7 f filters"
    b.s["priorities"]["p1"] = True
    b.s["filters"]["ready"] = False
    assert model.filter_summary(b.s) == "Running, Blocked \u00b7 p1 \u00b7 f filters"
    b.s["filters"] = {f: False for f in model.FILTERS}
    assert model.filter_summary(b.s) == "No states \u00b7 p1 \u00b7 f filters"
    b.s["filters"] = {f: True for f in model.FILTERS}
    b.s["priorities"] = {p: False for p in model.PRIORITIES}
    assert model.filter_summary(b.s) == "All states \u00b7 f filters"


def test_selection_change_from_the_host_reads_only_that_task_body():
    b = board()
    n = len(b.sent)
    b.apply(model.select(b.s, "0105"))
    assert b.ops()[n:] == [(model.OP_SHOW, {"task": "0105"})]
    assert b.s["detail"] is None, "the row facts show at once; the body fills when it arrives"
    b.apply(model.select(b.s, ""))
    assert b.s["selected"] == "" and b.ops()[n:] == [(model.OP_SHOW, {"task": "0105"})]


def test_empty_result_says_which_filters_are_on_and_how_to_turn_more_on():
    b = board(query="zzz")
    assert model.empty_text(b.s) == (
        'Nothing matches "zzz" with Running, Ready and Blocked on. '
        "Turn on Proposed or Backlog (F then P or B), or clear the text filter."
    )
    b = board(filters={"proposed"}, query="")
    b.s["tasks"] = [t for t in b.s["tasks"] if t["state"] != "proposed"]
    assert model.empty_text(b.s) == "Nothing to show with Proposed on. Turn on Running, Ready, Blocked or Backlog (F then R, Y, W or B)."
    assert model.empty_text(board(filters=set()).s) == (
        "Every state filter is off. Turn on Running, Ready, Blocked, Proposed or Backlog (F then R, Y, W, P or B)."
    )
    assert model.empty_text(board(filters=set(model.FILTERS), query="zzz").s) == (
        'Nothing matches "zzz" with every state on. Clear the text filter.'
    )


def test_layer_keys_are_distinct_and_avoid_the_host_reserved_keys():
    assert model.LAYER_STATE_KEYS == {"r": "running", "y": "ready", "w": "blocked", "p": "proposed", "b": "backlog"}
    reserved = set("hjkl")
    assert not reserved & set(model.LAYER_STATE_KEYS) and not reserved & set("c")


# ── Filter layer, priority filter, search, footer (board keyboard-first rework) ─


def key(b, k):
    """Feed a main-layer or filter-layer key; None means the model ignored it."""
    out = model.layer_key(b.s, k)
    if out is not None:
        b.apply(out)
    return out


def on_states(b):
    return {f for f, v in b.s["filters"].items() if v}


def test_f_enters_the_layer_and_escape_enter_or_f_leave_it():
    for leave in ("escape", "enter", "f"):
        b = board()
        assert b.s["layer"] == "main"
        b.apply(model.enter_filter_layer(b.s))
        assert b.s["layer"] == "filter"
        key(b, leave)
        assert b.s["layer"] == "main", leave


def test_layer_letters_toggle_state_filters():
    b = board()
    b.apply(model.enter_filter_layer(b.s))
    key(b, "p")
    key(b, "b")
    key(b, "y")
    assert on_states(b) == {"running", "blocked", "proposed", "backlog"}
    key(b, "r")
    key(b, "w")
    assert on_states(b) == {"proposed", "backlog"}
    assert b.s["layer"] == "filter", "toggling does not leave the layer"


def test_layer_digits_toggle_priority_filters_and_never_set_priority():
    b = board()
    n = len(b.sent)
    b.apply(model.enter_filter_layer(b.s))
    key(b, "1")
    key(b, "2")
    assert {p for p, v in b.s["priorities"].items() if v} == {"p1", "p2"}
    key(b, "1")
    assert {p for p, v in b.s["priorities"].items() if v} == {"p2"}
    assert [o for o, _ in b.ops()[n:]] == [] or all(o == model.OP_SHOW for o, _ in b.ops()[n:]), "no OP_SET"
    assert model.OP_SET not in [o for o, _ in b.ops()]


def test_layer_c_resets_state_and_priority_filters_to_defaults_but_keeps_the_query():
    b = board(query="task")
    b.apply(model.enter_filter_layer(b.s))
    key(b, "p")
    key(b, "r")
    key(b, "3")
    key(b, "c")
    assert on_states(b) == model.FILTERS_ON_AT_START and not any(b.s["priorities"].values())
    assert b.s["query"] == "task"


def test_layer_swallows_other_keys_including_the_host_movement_keys_it_must_not_claim():
    b = board()
    b.apply(model.enter_filter_layer(b.s))
    before = b.s
    for k in ("z", "j", "k", "h", "l", "/", "e"):
        out = model.layer_key(b.s, k)
        assert out is None or out[0] == before, k
    assert b.s["layer"] == "filter"


def test_main_layer_ignores_state_letters_so_b_and_p_no_longer_toggle():
    b = board()
    assert model.layer_key(b.s, "b") is None and model.layer_key(b.s, "p") is None
    assert not hasattr(model, "FILTER_KEYS")


def test_no_priority_selected_means_every_priority_including_unset():
    b = board(filters=set(model.FILTERS))
    assert {t["id"] for t in model.visible_tasks(b.s)} == {t["id"] for t in b.s["tasks"]}
    b.s["priorities"]["p1"] = True
    got = model.visible_tasks(b.s)
    assert got and {t["priority"] for t in got} == {"p1"}, "unset excluded once any is selected"
    b.s["priorities"]["p2"] = True
    assert {t["priority"] for t in model.visible_tasks(b.s)} == {"p1", "p2"}


def test_toggle_priority_filter_moves_a_hidden_selection_to_the_first_row():
    b = board()
    assert b.s["selected"] == "0101"
    b.apply(model.toggle_priority(b.s, "p3"))
    assert b.s["priorities"]["p3"] is True
    assert b.s["selected"] == "0105"


def test_unknown_priority_filter_is_refused():
    with pytest.raises(KeyError):
        model.toggle_priority(board().s, "p9")


def test_priority_chip_counts_follow_text_and_state_filters_but_not_the_priority_filter():
    b = board(filters={"ready"})
    assert model.priority_counts(b.s) == {"p0": 0, "p1": 2, "p2": 1, "p3": 0, "p4": 0}
    b.s["priorities"]["p2"] = True
    assert model.priority_counts(b.s) == {"p0": 0, "p1": 2, "p2": 1, "p3": 0, "p4": 0}
    b.s["query"] = "0106"
    assert model.priority_counts(b.s) == {"p0": 0, "p1": 1, "p2": 0, "p3": 0, "p4": 0}


def test_state_chip_counts_follow_the_priority_filter():
    b = board(filters=set())
    b.s["priorities"]["p1"] = True
    assert model.filter_counts(b.s) == {"running": 1, "ready": 2, "blocked": 1, "proposed": 0, "backlog": 0}


@pytest.mark.parametrize("pri", [set(c) for r in range(3) for c in itertools.combinations(model.PRIORITIES, r)],
                         ids=lambda p: "+".join(sorted(p)) or "any")
@pytest.mark.parametrize("on", [set(c) for r in range(len(model.FILTERS) + 1) for c in itertools.combinations(model.FILTERS, r)],
                         ids=lambda on: "+".join(sorted(on)) or "none")
def test_chip_counts_equal_group_headers_and_rows_under_priority_filters(on, pri):
    b = board(filters=on)
    b.s["priorities"] = {p: p in pri for p in model.PRIORITIES}
    chips = model.filter_counts(b.s)
    tops = {g["key"]: len(g["items"]) for g in model.outline(b.s)}
    for key_, name in (("running", "running"), ("proposed", "proposed"), ("backlog", "backlog")):
        assert tops.get(key_, 0) == (chips[name] if name in on else 0), key_
    # A priority chip counts the rows that appear once it alone is selected.
    chips_p = model.priority_counts(b.s)
    for p in model.PRIORITIES:
        solo = copy.deepcopy(b.s)
        solo["priorities"] = {q: q == p for q in model.PRIORITIES}
        assert len(model.outline_ids(solo)) == chips_p[p], p


def test_search_opens_with_slash_find_and_keeps_or_clears_on_close():
    b = board()
    b.apply(model.start_search(b.s))
    assert b.s["searching"]
    b.apply(model.set_query(b.s, "beta"))
    b.apply(model.end_search(b.s, clear=False))
    assert not b.s["searching"] and b.s["query"] == "beta"
    b.apply(model.start_search(b.s))
    assert b.s["query"] == "beta", "reopening edits the kept query"
    b.apply(model.end_search(b.s, clear=True))
    assert not b.s["searching"] and b.s["query"] == ""


def test_closed_search_with_a_query_shows_one_muted_line():
    b = board(query="auth")
    assert model.query_line(b.s) == 'Filter "auth" \u00b7 \u2318F edit \u00b7 Esc clear'
    b.s["searching"] = True
    assert model.query_line(b.s) == ""
    assert model.query_line(board().s) == ""


def test_footer_keys_per_layer():
    b = board()
    assert model.footer_keys(b.s) == [("j/k", "move"), ("0-4", "priority"), ("f", "filters"), ("\u2318F", "search"), ("r", "refresh")]
    b.apply(model.enter_filter_layer(b.s))
    assert model.footer_keys(b.s) == [("r", "running"), ("y", "ready"), ("w", "blocked"), ("p", "proposed"), ("b", "backlog"),
                                      ("0-4", "priority"), ("c", "reset"), ("Esc", "done")]
    b = board()
    b.apply(model.start_search(b.s))
    assert model.footer_keys(b.s) == [("Enter", "keep"), ("Esc", "clear")]


def test_footer_adds_ask_again_and_escape_only_when_relevant():
    b = board(query="x")
    assert ("Esc", "clear") in model.footer_keys(b.s)
    b = board()
    b.s["write_blocked"] = True
    assert ("e", "ask again") in model.footer_keys(b.s)
    assert ("e", "ask again") not in model.footer_keys(board().s)


def test_empty_result_names_priority_filters_and_how_to_reset_them():
    b = board(filters=set(model.FILTERS))
    b.s["priorities"]["p0"] = True
    assert model.empty_text(b.s) == "Nothing to show with every state on, priority p0. Turn off p0 (F then 0, or C to reset)."


def test_freed_line_puts_state_and_reason_before_the_title():
    assert model.freed_line({"id": "0111", "title": "Board themes", "state": "backlog", "why": "hidden by filters"}) == \
        "0111 \u00b7 backlog \u00b7 hidden by filters \u00b7 Board themes"
    assert model.freed_line({"id": "0105", "title": "T", "state": "backlog", "why": "in backlog"}) == "0105 \u00b7 in backlog \u00b7 T"
    assert model.freed_line({"id": "0104", "title": "T", "state": "blocked", "why": ""}) == "0104 \u00b7 blocked \u00b7 T"
    assert model.freed_line({"id": "0108", "title": "T", "state": "blocked", "why": "under 0104"}) == "0108 \u00b7 blocked \u00b7 under 0104 \u00b7 T"
