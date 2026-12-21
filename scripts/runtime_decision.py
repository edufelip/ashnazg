"""Evaluate the I80 research gate without launching a runtime."""
from math import isfinite


def decision(*, recurring, both_miss, alternatives_exhausted, maintainable,
             matched=None, equivalent=None, ratio=None):
    if not all(v is True for v in (recurring, both_miss, alternatives_exhausted, maintainable)):
        return "defer"
    if matched is None and equivalent is None and ratio is None:
        return "prototype_only"
    if (matched is not True or equivalent is not True or type(ratio) not in (int, float)
            or not isfinite(ratio) or ratio < 1.25):
        return "stop"
    return "review_expansion"
