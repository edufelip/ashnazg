# Android bundles and simulated services

`android_bundle_check.py` hashes selected JavaScript/Hermes and native library
members from an APK ZIP. It rejects missing, empty, placeholder, oversized, or
ABI-mismatched members. A Metro row additionally requires an explicit ready
receipt with a matching served-bundle digest. When checking an application
ID, pass an independently obtained APK doctor report for the same bytes as
`doctor_report`. The result describes packaged assets. Actual runtime bundle
selection still needs an observed application marker. Native and
Compose rows may intentionally use `bundle_kind: "none"`.

`android_simulated_services.py` emits receipts with `mode: "simulated"`, route
names, status codes, and redacted request summaries. It never claims
production reachability or real authentication. A `/location` response is
recorded as `location_data_observed`; it cannot satisfy a permission-dialog
assertion, which remains `permission_dialog_unobserved` until UI evidence is
collected.
