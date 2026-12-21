import copy
import io
import unittest

try:
    from PIL import Image
except ImportError:
    Image = None
from scripts import android_profiles as runner


class ProfileTest(unittest.TestCase):
    viewport = [200, 300]

    def setUp(self):
        self.profile = runner.profiles(self.viewport)[0]
        self.nodes = [{"testId": runner.TITLE, "text": self.profile["id"]},
                      {"testId": runner.CONTROL, "enabled": True,
                       "rect": [20, 60, 180, 100], "text": "Continue"}]
        if Image is None:
            self.skipTest("Pillow is required for Android fixture pixels")
        with io.BytesIO() as data:
            Image.new("RGB", self.viewport, color="white").save(data, "PNG")
            self.frame = data.getvalue()

    def test_missing_is_an_observation_only_on_complete_matching_state(self):
        tree = {"nodes": self.nodes, "truncated": False}
        self.assertEqual("visible", runner.observe(self.profile, tree, self.frame))
        self.nodes.pop()
        self.assertEqual("missing", runner.observe(self.profile, tree, self.frame))
        for invalid in (dict(tree, truncated=True), {"nodes": self.nodes}):
            with self.assertRaises(RuntimeError):
                runner.observe(self.profile, invalid, self.frame)
        self.nodes[0]["text"] = "wrong"
        with self.assertRaises(RuntimeError):
            runner.observe(self.profile, tree, self.frame)

    def test_visual_negative_control_uses_the_baseline_button_rectangle(self):
        rect = self.nodes[1]["rect"]
        runner.check_button_pixels(self.frame, rect, True)
        with self.assertRaises(RuntimeError):
            runner.check_button_pixels(self.frame, rect, False)
        with io.BytesIO() as data:
            image = Image.new("RGB", self.viewport, color="white")
            image.paste("black", (22, 64, 50, 70))
            image.save(data, "PNG")
            runner.check_button_pixels(data.getvalue(), rect, False)
            with self.assertRaises(RuntimeError):
                runner.check_button_pixels(data.getvalue(), rect, True)

    def test_reject_incorrect_viewport_theme_or_label_and_clipped_control(self):
        tree = {"nodes": self.nodes, "truncated": False}
        for changes in [{"viewport": [200, 301]}, {"theme": "dark"}, {"locale": "pt-BR"}]:
            with self.assertRaises(RuntimeError):
                runner.observe(dict(self.profile, **changes), tree, self.frame)
        self.nodes[-1]["rect"][-1] = 301
        with self.assertRaises(RuntimeError):
            runner.observe(self.profile, tree, self.frame)

    def test_missing_control_is_detected_and_retained_as_failed_assertion(self):
        profiles = runner.profiles(self.viewport)
        rows = []
        for i, p in enumerate(profiles + [profiles[-1]]):
            seeded = i == 8
            rows.append({"id": p["id"] + ("-missing" if seeded else ""), "seeded_missing": seeded,
                         "frame": {"profile": p, "sha256": f"{i:064x}"},
                         "assertion": {"id": "continue_visible", "profile": p,
                                       "observed": "missing" if seeded else "visible",
                                       "result": "failed" if seeded else "passed"}})
        runner.verify(rows, self.viewport)
        for field, value in [("assertion", {"result": "passed"}), ("frame", {"profile": profiles[0]}),
                             ("frame", {"sha256": rows[0]["frame"]["sha256"]})]:
            broken = copy.deepcopy(rows)
            broken[-1][field].update(value)
            with self.assertRaises(RuntimeError):
                runner.verify(broken, self.viewport)
        with self.assertRaises(RuntimeError):
            runner.verify(rows[:-1], self.viewport)
