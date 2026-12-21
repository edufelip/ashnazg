# Shared cross-platform flows

These schema-1 objects describe intent, not a device command script.  A
recorder parses one object with `scripts.flow_spec.parse_flow`, resolves it for
`ios` or `android`, and records the same assertion IDs on both platforms.
Selectors are accessibility/test IDs (or one exact text selector); coordinates,
credentials, network URLs, and backend-specific commands are not part of this
format.  An override can change only `target`, `value`, `equals`, `direction`,
or `timeout_ms`.

The Android fixture IDs used by the checked-in smoke are the IDs exported by
`agent-android/fixture`: `frame_marker`, `increment`, `input`, and `password`.
The profile matrix below preserves the existing iOS IDs from
`research/x86sim/app_profiles.py`; Android profile evidence is intentionally
unqualified until a verified Android tree supplies those IDs.

## Fixture counter smoke

```json
{
  "schema": 1,
  "case_id": "fixture.counter",
  "requires": ["ui.tree", "ui.tap", "ui.screenshot"],
  "steps": [
    {"id": "fixture.frame.initial", "op": "assert_visible", "target": {"testId": "frame_marker"}},
    {"id": "fixture.counter.tap", "op": "tap", "target": {"testId": "increment"}},
    {"id": "fixture.frame.after", "op": "assert_visible", "target": {"testId": "frame_marker"}},
    {"id": "fixture.counter.screenshot", "op": "screenshot", "timeout_ms": 5000}
  ]
}
```

## Guest home intent

```json
{
  "schema": 1,
  "case_id": "guest.home",
  "requires": ["ui.tree", "ui.tap"],
  "steps": [
    {"id": "enter", "op": "tap", "target": {"testId": "login-guest-cta"}},
    {"id": "ready", "op": "assert_visible", "target": {"testId": "home-feed"}, "timeout_ms": 5000,
     "platforms": {"ios": {"target": {"testId": "home-location-place"}}}}
  ]
}
```

## Map movement evidence

The flow supplies the action/assertion IDs.  `scripts/map_evidence.py` still
requires structured inspector markers containing both
`RNMBXMapViewComponentView #home-map-view` and `MapboxMaps.MapView`, a
sanitized actual HTTP 200 tile/style receipt (`kind`, `status`, `actual`,
host/path), two PNGs, and the ordered sequence Search Here absent → swipe →
Search Here visible → tap → Search Here absent before it can return `pass`.

```json
{
  "schema": 1,
  "case_id": "guest.map.movement",
  "requires": ["ui.tree", "ui.tap", "ui.screenshot"],
  "steps": [
    {"id": "map.present", "op": "assert_visible", "target": {"testId": "home-map-view"}},
    {"id": "map.before", "op": "screenshot"},
    {"id": "map.pan", "op": "swipe", "target": {"testId": "home-map-view"}, "direction": "up", "timeout_ms": 5000},
    {"id": "map.search_here", "op": "assert_visible", "target": {"testId": "search-here"}},
    {"id": "map.tap_search_here", "op": "tap", "target": {"testId": "search-here"}},
    {"id": "map.search_here.dismissed", "op": "assert_absent", "target": {"testId": "search-here"}},
    {"id": "map.after", "op": "screenshot"}
  ]
}
```

## Signed-out profile matrix

The four profiles are separate cases and separate qualification history.  They
never type a credential, create an account, send mail/SMS, or depend on a
logged-in state.

| Case | Bundle | Ordered controls and destinations |
| --- | --- | --- |
| HouseGains | `com.housegains.app.dev` | `theme-choose.sticker` → `housegains.auth.email`; `housegains.auth.forgot` → `housegains.auth.back`; `housegains.auth.back` → `housegains.auth.password` |
| MyChampions | `com.edufelip.mychampions.dev` | `auth.signIn.forgotPasswordLink` → `auth.forgotPassword.emailInput`; `auth.forgotPassword.backToSignInButton` → `auth.signIn.passwordInput` |
| Comradia | `com.edufelip.comradia.dev` | `welcome-cta-login` → `register-phone-input`; `register-back` → `welcome-cta-start` |
| EasyPolitics | `com.edufelip.easypolitics.dev` | `nav-metodologia` → `budget-stage-initial`; `nav-sources` → `sheet-close`; `sheet-close` → `budget-stage-initial` |

### HouseGains

```json
{
  "schema": 1,
  "case_id": "profile.housegains.signed_out",
  "requires": ["ui.tree", "ui.tap"],
  "steps": [
    {"id": "theme-choose.sticker", "op": "assert_visible", "target": {"testId": "theme-choose.sticker"}},
    {"id": "housegains.auth.choose_sticker", "op": "tap", "target": {"testId": "theme-choose.sticker"}},
    {"id": "housegains.auth.email", "op": "assert_visible", "target": {"testId": "housegains.auth.email"}},
    {"id": "housegains.auth.open_forgot", "op": "tap", "target": {"testId": "housegains.auth.forgot"}},
    {"id": "housegains.auth.back", "op": "assert_visible", "target": {"testId": "housegains.auth.back"}},
    {"id": "housegains.auth.return", "op": "tap", "target": {"testId": "housegains.auth.back"}},
    {"id": "housegains.auth.password", "op": "assert_visible", "target": {"testId": "housegains.auth.password"}}
  ]
}
```

### MyChampions

```json
{
  "schema": 1,
  "case_id": "profile.mychampions.signed_out",
  "requires": ["ui.tree", "ui.tap"],
  "steps": [
    {"id": "auth.signIn.emailInput", "op": "assert_visible", "target": {"testId": "auth.signIn.emailInput"}},
    {"id": "auth.signIn.open_forgot", "op": "tap", "target": {"testId": "auth.signIn.forgotPasswordLink"}},
    {"id": "auth.forgotPassword.emailInput", "op": "assert_visible", "target": {"testId": "auth.forgotPassword.emailInput"}},
    {"id": "auth.forgotPassword.return", "op": "tap", "target": {"testId": "auth.forgotPassword.backToSignInButton"}},
    {"id": "auth.signIn.passwordInput", "op": "assert_visible", "target": {"testId": "auth.signIn.passwordInput"}}
  ]
}
```

### Comradia

```json
{
  "schema": 1,
  "case_id": "profile.comradia.signed_out",
  "requires": ["ui.tree", "ui.tap"],
  "steps": [
    {"id": "welcome.initial", "op": "assert_visible", "target": {"testId": "welcome-cta-start"}},
    {"id": "welcome-cta-login", "op": "tap", "target": {"testId": "welcome-cta-login"}},
    {"id": "register-phone-input", "op": "assert_visible", "target": {"testId": "register-phone-input"}},
    {"id": "register-back", "op": "tap", "target": {"testId": "register-back"}},
    {"id": "welcome-cta-start", "op": "assert_visible", "target": {"testId": "welcome-cta-start"}}
  ]
}
```

### EasyPolitics

```json
{
  "schema": 1,
  "case_id": "profile.easypolitics.signed_out",
  "requires": ["ui.tree", "ui.tap"],
  "steps": [
    {"id": "nav-metodologia", "op": "assert_visible", "target": {"testId": "nav-metodologia"}},
    {"id": "nav-metodologia.open", "op": "tap", "target": {"testId": "nav-metodologia"}},
    {"id": "budget-stage-methodology", "op": "assert_visible", "target": {"testId": "budget-stage-initial"}},
    {"id": "nav-sources", "op": "tap", "target": {"testId": "nav-sources"}},
    {"id": "sheet-close", "op": "tap", "target": {"testId": "sheet-close"}},
    {"id": "budget-stage-initial", "op": "assert_visible", "target": {"testId": "budget-stage-initial"}}
  ]
}
```

## Evidence boundary

`fresh`, `relaunch`, and `reuse` are separate modes.  A pooled or retained
result cannot enter the fresh-device denominator.  Missing readiness, reserve,
cleanup, screenshot, or network evidence is `unknown`/`inconclusive`; it is not
converted to zero or a pass.

