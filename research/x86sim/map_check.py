"""Meer guest map interaction. The screenshots still require inspection for actual tiles."""
import json
import struct
import time


def map_container(t, snap, bundle):
    # Mapbox exposes the attribution button as a leaf. Its path identifies the
    # underlying full-screen native map, even when the map has no ref of its own.
    for el in snap["elements"]:
        if (el.get("app") != bundle or el.get("role") != "button" or el.get("id")
                or el.get("covered") or el.get("offscreen") or not el.get("ref")):
            continue
        card = json.loads(t.phone("ax-inspect", el["ref"], "--json"))
        path = (card.get("more") or {}).get("path", [])
        if (card.get("schema") == 1 and card.get("app") == bundle
                and card.get("ref") == el["ref"] and not card.get("covered")
                and not card.get("offscreen") and min(card["frame"][2:]) > 0
                and "RNMBXMapViewComponentView #home-map-view" in path
                and "MapboxMaps.MapView" in path):
            t.report["map_source"] = "ax-inspect MapboxMaps.MapView under #home-map-view"
            return {"frame": [0, 0, *snap["screen"]]}, snap["screen"]
    return None


def map_check(t, bundle):
    def locate(target):
        snap = t.query("snapshot")
        matches = [e for e in snap["elements"] if e["app"] == bundle and e.get("id") == target
                   and not e.get("covered") and not e.get("offscreen") and min(e["frame"][2:]) > 0]
        if len(matches) > 1:
            raise RuntimeError("ambiguous map target " + target)
        if not matches and target == "home-map-view":
            return map_container(t, snap, bundle)
        return (matches[0], snap["screen"]) if matches else None

    def tap(target):
        t.wait(lambda: locate(target), 40, target)
        t.phone("tap", locate(target)[0]["ref"])

    tap("login-guest-cta")
    tap("home-mode-map-button")
    t.wait(lambda: locate("home-map-default-notice-ok") or locate("home-map-view"),
           30, "default location notice or map")
    for _ in range(3):
        time.sleep(.8)
        notice = locate("home-map-default-notice-ok")
        if not notice:
            break
        t.phone("tap", notice[0]["ref"])
    t.wait(lambda: locate("home-map-view") and not locate("home-map-default-notice-ok"),
           30, "map after notice")
    # Tiles load asynchronously after the native view and its controls appear.
    time.sleep(18)
    if locate("home-map-search-here-button"):
        raise RuntimeError("Search Here already present before swipe")
    before = t.out / "map-before.png"
    t.phone("screenshot", str(before))
    element, (width, height) = locate("home-map-view")
    x, y, w, h = element["frame"]
    with before.open("rb") as f:
        header = f.read(24)
    if header[:8] != b"\x89PNG\r\n\x1a\n":
        raise RuntimeError("map screenshot is not PNG")
    pw, ph = struct.unpack(">II", header[16:])
    start, end = (str(round((x + w * k) * pw / width)) for k in (.78, .23))
    mid = str(round((y + h * .5) * ph / height))
    for i in range(3):
        t.phone("swipe", start, mid, end, mid, "700")
        time.sleep(2)
        if locate("home-map-search-here-button"):
            t.report["map_swipes"] = i + 1
            break
    else:
        raise RuntimeError("Search Here did not appear after moving the map")
    time.sleep(5)
    t.phone("screenshot", str(t.out / "map-after.png"))
    tap("home-map-search-here-button")
    t.wait(lambda: locate("home-map-view") and not locate("home-map-search-here-button"),
           15, "map after Search Here")
    t.stage("map_interaction")
    t.report["map_tiles"] = "requires visual verification"
