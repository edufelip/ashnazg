"""Built-in signed-out iOS smoke journeys. Profile selection never loads user code."""
import plistlib
import re

# Each pair is a unique control to tap and a test ID on the destination screen.
_ROUTES = {
    "housegains": (
        "com.housegains.app.dev", "theme-choose.sticker",
        ("theme-choose.sticker", "housegains.auth.email"),
        ("housegains.auth.forgot", "housegains.auth.back"),
        ("housegains.auth.back", "housegains.auth.password"),
    ),
    "mychampions": (
        "com.edufelip.mychampions.dev", "auth.signIn.emailInput",
        ("auth.signIn.forgotPasswordLink", "auth.forgotPassword.emailInput"),
        ("auth.forgotPassword.backToSignInButton", "auth.signIn.passwordInput"),
    ),
    "comradia": (
        "com.edufelip.comradia.dev", "welcome-cta-start",
        ("welcome-cta-login", "register-phone-input"),
        ("register-back", "welcome-cta-start"),
    ),
    "easypolitics": (
        "com.edufelip.easypolitics.dev", "nav-metodologia",
        ("nav-metodologia", "budget-stage-initial"),
        ("nav-sources", "sheet-close"),
        ("sheet-close", "budget-stage-initial"),
    ),
}


def get_profile(name):
    if name not in _ROUTES:
        raise ValueError("unknown app profile")
    bundle, target, *pairs = _ROUTES[name]
    steps = [{"action": "assert_visible", "id": target, "timeout_s": 30}]
    for control, destination in pairs:
        steps.extend(({"action": "tap_id", "id": control, "timeout_s": 25},
                      {"action": "assert_visible", "id": destination, "timeout_s": 30}))
    return {"name": name, "bundle": bundle, "target": target, "steps": steps}


def check_fixture(app, info, profile):
    if not info["valid"] or info["bundle_id"] != profile["bundle"]:
        raise ValueError("expected a matching arm64 DEV simulator app")
    exe = info["executable"]["path"]
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]*", exe) or exe == "main.jsbundle":
        raise ValueError("invalid executable name")
    for name in ("Info.plist", exe, "main.jsbundle"):
        path = app / name
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"missing or unsafe {name}")
    manifest = plistlib.loads((app / "Info.plist").read_bytes()).get("UIApplicationSceneManifest")
    if not isinstance(manifest, dict) or not manifest:
        raise ValueError("expected a scene-enabled build")
    with (app / "main.jsbundle").open("rb") as stream:
        if stream.read(8) != bytes.fromhex("c61fbc03c103191f"):
            raise ValueError("expected embedded Hermes bytecode")
