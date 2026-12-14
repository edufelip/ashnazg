import json
import unittest
from unittest.mock import Mock

from map_check import map_container


class MapContainerTests(unittest.TestCase):
    def setUp(self):
        self.button = dict(app="dev", ref="e90", role="button", frame=[350, 739, 44, 44])
        self.snap = dict(screen=[402, 874], elements=[self.button])
        self.trial = Mock(report={})
        self.path = ["RNMBXMapViewComponentView #home-map-view", "RNMBXMapView", "MapboxMaps.MapView"]

    def inspect(self, **changes):
        self.trial.phone.return_value = json.dumps({
            "schema": 1, **self.button, "more": {"path": self.path}, **changes,
        })
        return map_container(self.trial, self.snap, "dev")

    def test_checks_the_attribution_buttons_map_ancestors(self):
        element, screen = self.inspect()
        self.assertEqual(element["frame"], [0, 0, *screen])
        self.trial.phone.assert_called_once_with("ax-inspect", "e90", "--json")

    def test_rejects_another_app_stale_ref_or_wrong_native_view(self):
        for invalid in (dict(covered=True), dict(app="other"), dict(ref="e88"),
                        dict(more={"path": self.path[1:]}), dict(more={"path": self.path[:-1]})):
            self.assertIsNone(self.inspect(**invalid))
        self.assertEqual(self.trial.report, {})

    def test_does_not_probe_a_covered_or_unrelated_leaf(self):
        self.button["covered"] = True
        self.assertIsNone(self.inspect())
        self.trial.phone.assert_not_called()
