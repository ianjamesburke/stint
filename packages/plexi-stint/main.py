"""Stint Board: an outline of Stint tasks over approved typed stint CLI operations.

All task data and every change goes through the four declared operations in
manifest.toml. State transitions live in app/model.py; this file only maps SDK
events to the model and model requests to effects.
"""

import time

from plexi_sdk import log, state
from plexi_sdk.effects import CancelTimer, CliOperation, SetState, SetTimer, SetTitle
from plexi_sdk.events import (
    CliOperationResult,
    FocusGained,
    FocusLost,
    PaneHidden,
    PaneShown,
    KeyEvent,
    TimerFired,
    UiAction,
    UiValueChange,
)

from app import model
from app import ui as app_ui

KEY_PRIORITY = {"0": "p0", "1": "p1", "2": "p2", "3": "p3", "4": "p4"}


def _board():
    return state.get("board") or model.new_state()


def _effects(new_state, requests, *, tick=True):
    # The clock only feeds elapsed time; it is read here so the model stays pure.
    out: list = [SetState({"board": model.set_clock(new_state, time.time()) if tick else new_state})]
    for r in requests:
        log.info(f"Stint Board: request {r['request_id']} {r['operation_id']}")
        out.append(CliOperation(request_id=r["request_id"], operation_id=r["operation_id"], values=r["values"]))
    return out


def init(size, args):
    log.info("Stint Board: init")
    # A seeded board (view render --state) survives init, clock included; events move the clock.
    s, requests = model.start(state.get("board"))
    return [SetTitle("Stint Board"), SetTimer(id=model.TIMER_REFRESH, delay_ms=model.REFRESH_MS, repeat=True),
            *_effects(s, requests, tick=False)]


def _log_filters(old, new):
    """Info trace for every layer change and filter toggle, whichever path made it."""
    if old["layer"] != new["layer"]:
        log.info(f"Stint Board: filter layer {'enter' if new['layer'] == 'filter' else 'leave'}")
    for name in model.FILTERS:
        if old["filters"][name] != new["filters"][name]:
            log.info(f"Stint Board: state filter {name} {'on' if new['filters'][name] else 'off'}")
    for name in model.PRIORITIES:
        if old["priorities"][name] != new["priorities"][name]:
            log.info(f"Stint Board: priority filter {name} {'on' if new['priorities'][name] else 'off'}")


def _key(s, event):
    if s["searching"]:
        return None  # the field owns keys; Enter and Escape arrive as search-submit and search-cancel
    key = event.key
    layered = model.layer_key(s, key)
    if layered is not None:
        _log_filters(s, layered[0])
        return layered
    if key in KEY_PRIORITY:
        return model.request_priority(s, KEY_PRIORITY[key])
    if key == "/":
        return model.start_search(s)
    if key == "escape":
        return model.dismiss_notice(model.end_search(s, clear=True)[0])
    if key == "r":
        edit = s["edit"]
        if edit and edit["state"] in ("conflict", "failed", "uncertain"):
            return model.retry(s)
        return model.refresh(s)
    if key == "e":
        return model.retry_write(s)
    return None


def _action(s, handler_id):
    if handler_id.startswith("prio:"):
        return model.request_priority(s, handler_id.split(":", 1)[1])
    if handler_id in ("search-done", "search-submit"):
        return model.end_search(s, clear=False)
    if handler_id in ("search-clear", "search-cancel"):
        return model.end_search(s, clear=True)
    if handler_id == "filters":
        out = model.layer_key(s, "f") if s["layer"] == "main" else model.leave_filter_layer(s)
        _log_filters(s, out[0])
        return out
    if handler_id == "find":
        return model.start_search(s)
    if handler_id == "retry":
        return model.retry(s)
    if handler_id == "refresh":
        return model.refresh(s)
    if handler_id.startswith("filter:"):
        name = handler_id.split(":", 1)[1]
        if name in model.FILTERS:
            out = model.toggle_filter(s, name)
            _log_filters(s, out[0])
            return out
    if handler_id.startswith("pfilter:"):
        name = handler_id.split(":", 1)[1]
        if name in model.PRIORITIES:
            out = model.toggle_priority(s, name)
            _log_filters(s, out[0])
            return out
    return None


def update(event):
    s = _board()
    result = None
    if isinstance(event, KeyEvent) and event.pressed:
        result = _key(s, event)
    elif isinstance(event, UiAction):
        result = _action(s, event.handler_id)
    elif isinstance(event, UiValueChange) and event.handler_id == "search":
        result = model.set_query(s, event.value)
    elif isinstance(event, UiValueChange) and event.handler_id == "select":
        result = model.select(s, event.value)
    elif isinstance(event, TimerFired) and event.id == model.TIMER_REFRESH:
        result = model.on_tick(s)
    elif isinstance(event, FocusGained):
        s2, reqs = model.on_focus(s)
        return [SetTimer(id=model.TIMER_REFRESH, delay_ms=model.REFRESH_MS, repeat=True), *_effects(s2, reqs)]
    elif isinstance(event, PaneShown):
        s2, reqs = model.on_shown(s)
        return [SetTimer(id=model.TIMER_REFRESH, delay_ms=model.REFRESH_MS, repeat=True), *_effects(s2, reqs)]
    elif isinstance(event, PaneHidden):
        s2, reqs = model.on_hidden(s)
        return [CancelTimer(id=model.TIMER_REFRESH), *_effects(s2, reqs)]
    elif isinstance(event, FocusLost):
        s2, reqs = model.on_blur(s)
        return [CancelTimer(id=model.TIMER_REFRESH), *_effects(s2, reqs)]
    elif isinstance(event, CliOperationResult):
        result = model.on_result(s, event.request_id, event.ok, event.data, event.error_code, event.error)
    if result is None:
        return []
    return _effects(*result)


def view():
    return app_ui.build_view(_board())
