"""A disposable form with local actions, independent panels and a fixed dataset."""

from __future__ import annotations

from ..frontier import identifier
from ..suite_io import encode, sha
from .contracts import resource_key


def _exact(value, keys):
    if not isinstance(value, dict) or value.keys() != keys:
        raise ValueError("invalid detour fixture entry")


class Fixture:
    """Only declared panels can serve as detours. They cannot write the dataset."""

    offline_only = True

    def __init__(self, data, seed):
        keys = {"start", "fields", "actions", "panels", "dataset"}
        if not isinstance(data, dict) or not keys <= data.keys() or data.keys() - keys - {"result_field"}:
            raise ValueError("invalid detour fixture")
        self.seed = seed
        self.screen = identifier(data["start"])
        self.fields = data["fields"]
        self.actions = data["actions"]
        self.dataset = data["dataset"]
        if (not isinstance(self.fields, dict) or not isinstance(self.actions, dict)
                or not isinstance(data["panels"], list) or not isinstance(self.dataset, list)):
            raise ValueError("invalid fixture fields, actions, panels or dataset")
        for name in self.fields:
            identifier(name)
        for key, action in self.actions.items():
            identifier(key)
            _exact(action, {"from", "to", "set"})
            identifier(action["from"])
            identifier(action["to"])
            self._validate_fields(action["set"])

        self.panels = {}
        self.active = None
        reserved = set(self.actions)
        for panel in data["panels"]:
            if not isinstance(panel, dict):
                raise ValueError("invalid panel")
            _exact({"reset_on_close": {}, **panel}, {"from", "panel", "open", "close", "reset_on_close"})
            self._validate_fields(panel.get("reset_on_close", {}))
            if identifier(panel["from"]) == identifier(panel["panel"]):
                raise ValueError("a panel must be a separate screen")
            for key in (panel["open"], panel["close"]):
                if identifier(key) in reserved:
                    raise ValueError("ambiguous panel control")
                reserved.add(key)
            self.panels[panel["open"]] = panel

        self.result = identifier(data["result_field"]) if "result_field" in data else None
        if self.result in self.fields or (self.dataset and not self.result):
            raise ValueError("expected a distinct result field")
        seen = set()
        for row in self.dataset:
            _exact(row, {"id", "match"})
            self._validate_fields(row["match"])
            key = resource_key(row["id"])
            if key in seen:
                raise ValueError("duplicate entity")
            seen.add(key)

    def _validate_fields(self, values):
        if not isinstance(values, dict) or not values.keys() <= self.fields.keys():
            raise ValueError("expected declared form fields")

    def read_only_panel(self, opening, closing):
        panel = self.panels.get(opening)
        if not panel or panel["from"] != self.screen or panel["close"] != closing or self.active:
            raise ValueError("detour is not an approved read-only panel here")
        return panel["panel"]

    def tap(self, key):
        if self.active:
            if key != self.active["close"]:
                raise ValueError("unexpected panel action")
            self.screen = self.active["from"]
            # A fixture fault can reset local UI state on return.
            self.fields.update(self.active.get("reset_on_close", {}))
            self.active = None
        elif key in self.panels and self.panels[key]["from"] == self.screen:
            self.active = self.panels[key]
            self.screen = self.active["panel"]
        else:
            action = self.actions.get(key)
            if not action or action["from"] != self.screen:
                raise ValueError("action unavailable on this screen")
            self.screen = action["to"]
            self.fields.update(action["set"])

    def snapshot(self):
        fields = dict(self.fields)
        if self.result:
            fields[self.result] = [
                row["id"] for row in self.dataset
                if all(encode(fields[k]) == encode(v) for k, v in row["match"].items())
            ]
        return {"screen": self.screen, "seed": self.seed,
                "dataset_sha256": sha(encode(self.dataset)), "fields": fields}
