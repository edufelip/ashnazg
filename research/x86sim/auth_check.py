"""Device auth/session test against the project's isolated localhost fixtures only."""
import json
import time
from urllib.parse import urlsplit

from journey import _is_success, _on_screen, _visible_matches
from trial import foreground


def local_success(records, bundle, port, method, path):
    for row in records:
        if row.get("app") != bundle or row.get("method") != method or not _is_success(row):
            continue
        url = urlsplit(row.get("url", ""))
        if url.scheme == "http" and url.netloc in (f"127.0.0.1:{port}", f"localhost:{port}") and url.path == path:
            return True
    return False


def open_confirmation(snapshot):
    """Accept only the expected SpringBoard prompt for this disposable DEV app."""
    elements = [e for e in snapshot["elements"] if e.get("app") == "com.apple.springboard" and e.get("layer") == "system" and _on_screen(e)]
    if not any(e.get("label") in ('Open in “GuiaBrechó Dev”?', 'Abrir em “GuiaBrechó Dev”?') for e in elements):
        return None
    buttons = [e for e in elements if e.get("role") == "button"
               and e.get("label") in ("Open", "Abrir") and e.get("ref")]
    return buttons[0]["ref"] if len(buttons) == 1 else None


def notification_denial(snapshot):
    system = [e for e in snapshot["elements"] if e.get("app") == "com.apple.springboard"
              and e.get("layer") == "system" and _on_screen(e)]
    if not any("GuiaBrechó Dev" in (e.get("label") or "") and
               "notification" in e["label"].lower() for e in system):
        return None
    deny = [e for e in system if e.get("role") == "button" and
            e.get("label") in ("Don’t Allow", "Don't Allow") and e.get("ref")]
    return deny[0]["ref"] if len(deny) == 1 else None


def auth_check(t, bundle, port):
    def snapshot():
        snap = t.query("snapshot")
        deny = notification_denial(snap)
        if deny:
            t.phone("tap", deny)
            time.sleep(1)
            snap = t.query("snapshot")
        return snap

    def response(method, path):
        data = json.loads(t.phone("net", "log", "--json"))
        return local_success(data["requests"], bundle, port, method, path)

    def find(target):
        matches = _visible_matches(snapshot(), bundle, target)
        if len(matches) > 1:
            raise RuntimeError("ambiguous target " + target)
        return matches[0] if matches else None

    def tap(target):
        t.wait(lambda: find(target), 20, target)
        t.phone("tap", find(target)["ref"])

    def alert(labels):
        matches = [el for el in t.query("snapshot")["elements"]
                   if el.get("app") == bundle and el.get("role") == "button"
                   and el.get("label") in labels and _on_screen(el)]
        if len(matches) == 1:
            t.phone("tap", matches[0]["ref"])
            return True
        return False

    def link(route, target):
        if find(target):
            raise RuntimeError("deep link target already visible")
        t.phone("openurl", "exp+meer://" + route)
        confirmed = False
        def linked():
            nonlocal confirmed
            snap = snapshot()
            ref = open_confirmation(snap)
            if ref and not confirmed:
                t.phone("tap", ref)
                confirmed = True
                return False
            return len(_visible_matches(snap, bundle, target)) == 1
        t.wait(linked, 25, target)
        t.stage("linked_" + route)

    t.wait(lambda: response("GET", "/mobile/config"), 20, "loopback fixture origin")
    t.stage("local_fixture")
    # Keep the first-launch software keyboard tutorial from covering the form.
    t.phone("keyboard", "hardware", "connect")
    # Deliberately invalid domain and synthetic input. No real account or token.
    t.phone("type", "sim@example.invalid", "--into", "id:login-email-input", "--clear", "--submit")
    t.wait(lambda: (find("login-email-input") or {}).get("value") == "sim@example.invalid",
           10, "fixture email readback")
    time.sleep(.6)  # allow the keyboard to finish dismissing
    # The fixture server validates the full POST. Never reveal secure text.
    t.phone("type", "simtest042", "--into", "id:login-password-input", "--clear", "--submit")
    time.sleep(.6)
    if not find("login-submit-button"):
        t.phone("swipe", "560", "1320", "560", "600", "500")
    tap("login-submit-button")
    t.wait(lambda: response("POST", "/auth/login"), 25, "local sign-in response")
    t.wait(lambda: find("home-search-button"), 30, "authenticated home")
    # iOS can offer to save the synthetic password after the form disappears.
    time.sleep(1)
    for item in snapshot()["elements"]:
        if (item.get("app") in (bundle, "com.apple.springboard") and _on_screen(item)
                and item.get("role") == "button" and item.get("label") in ("Not Now", "Agora não", "Ahora no")):
            t.phone("tap", item["ref"])
            break
    t.stage("signed_in")
    link("search", "search-input")
    # Relaunch directly from the linked screen to check persisted authentication.
    t.phone("terminate", bundle)
    t.wait(lambda: not any(a["running"] for a in t.query("app-state", bundle)["apps"]), 20, "process exit")
    t.launch(bundle, "home-search-button")
    if not foreground(t.query("app-state", bundle), bundle):
        raise RuntimeError("session was not restored in foreground")
    t.stage("session_restored")
    link("profile", "profile-edit-button")
    tap("profile-edit-button")
    t.wait(lambda: find("edit-profile-logout-button") or find("edit-profile-name-input"), 20, "edit profile")
    for _ in range(3):
        if find("edit-profile-logout-button"):
            break
        t.phone("swipe", "560", "1770", "560", "490", "500")
    tap("edit-profile-logout-button")
    t.wait(lambda: alert({"Log out", "Log Out", "Logout", "Sign out", "Sair", "Cerrar sesión"}),
           15, "confirm logout")
    t.wait(lambda: find("login-submit-button"), 30, "login after logout")
    t.wait(lambda: response("POST", "/auth/sessions/revoke"), 15, "local session revocation")
    t.stage("signed_out")
