"""Compatibility import for the Android fixture ladder.

The user-facing module is ``android_ladder``; the implementation-plan name is
kept as a thin alias so existing test and report callers do not fork semantics.
"""

from .android_ladder import *  # noqa: F401,F403

