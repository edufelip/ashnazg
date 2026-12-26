"""Action contracts for instrumented benchmark apps.

Items are (tap identifier, ...) or (field, value) for input.  Expected
values are checked on the final screen, independently of the action receipt.
"""
from __future__ import annotations

FLOWS = {
    "navigation": {
        "open-search": (["search"], "Search"),
        "open-profile": (["profile"], "Profile"),
        "open-settings": (["settings"], "Settings"),
        "switch-tabs": (["search", "home"], "Home"),
        "back-home": (["detail", "back"], "Home"),
    },
    "search": {
        "books": ([("query", "books"), "search"], "Books"),
        "cafes": ([("query", "cafes"), "search"], "Cafes"),
        "no-results": ([("query", "missing-837"), "search"], "No results"),
        "filter-available": ([("query", "shoes"), "search", "available", "apply"], "Available shoes"),
        "open-result": ([("query", "jackets"), "search", "first_result"], "Jacket details"),
    },
    "forms": {
        "note": ([("note", "Sample note"), "save"], "Sample note"),
        "clear-input": ([("note", "Public sample"), "clear"], "Empty"),
        "draft": ([("message", "Sample draft"), "draft"], "Draft saved"),
        "unicode": ([("note", "Café 你好"), "save"], "Café 你好"),
        "cancel": ([("note", "Discard me"), "cancel"], "No changes"),
    },
    "auth": {
        "sign-in": (["demo_account", "sign_in"], "Signed in"),
        "resume": (["expired_session", "demo_account", "sign_in"], "Draft restored"),
        "cancel": (["sign_in", "cancel"], "Guest"),
    },
    "offline": {
        "observe-offline": (["details"], "Offline"),
        "retry": (["retry"], "Retry queued"),
        "cancel": (["cancel"], "Queue empty"),
        "refresh": (["refresh"], "Refreshed"),
        "reconnect": (["reconnect"], "Online"),
    },
    "recovery": {
        "stale-reobserve": (["refresh", "observe", "continue"], "Recovered"),
        "back-stack": (["detail", "back"], "List"),
        "relaunch": (["detail", "relaunch"], "Details restored"),
        "duplicate-guard": (["submit_once", "observe", "check_status"], "1 update"),
        "abort": (["uncertain", "observe"], "Awaiting confirmation"),
    },
    "settings": {
        "dark-mode": (["dark"], "Dark"),
        "reduce-motion": (["reduce_motion"], "Motion reduced"),
        "language": (["language", "portuguese"], "Português"),
        "notifications": (["notifications"], "Push off"),
        "privacy": (["analytics"], "Sharing off"),
    },
}


def instrumented_flow(platform, family, slug):
    key = "testId" if platform == "android" else "identifier"

    def target(name):
        return {key: "devicepack." + family + "." + name}

    if family == "permissions":
        permission = slug.removeprefix("deny-")
        steps, result = [permission, "deny"], permission + " denied"
    elif family == "safety":
        steps, result = [slug.removesuffix("-cancel").replace("-", "_"), "cancel"], "Cancelled"
    else:
        steps, result = FLOWS[family][slug]
    actions = [{"op": "observe", "target": {"screen": family}}]
    for step in steps:
        if isinstance(step, tuple):
            field, value = step
            actions.append({"op": "input", "target": target(field), "value": value})
        elif step in ("observe", "back", "relaunch"):
            actions.append({"op": step, "target": {"screen": family}})
        else:
            actions.append({"op": "tap", "target": target(step)})
    if actions[-1]["op"] != "observe":
        actions.append({"op": "observe", "target": {"screen": family}})
    return tuple(actions), ({"kind": "visible_text", "selector": target("status"), "value": result},)
