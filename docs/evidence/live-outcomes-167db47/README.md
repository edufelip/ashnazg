# Live outcome checks in hosted CI

The five live checks and the Android accessibility audit, run at commit `167db47` in hosted CI. They ran on the notes and queue screens of the Android fixture, which hold only made-up text.

| Report | Device | Run |
| --- | --- | --- |
| [emulator-live-notes.json](emulator-live-notes.json) | Android emulator, API 35 | [Quality](https://github.com/edufelip/ashnazg/actions/runs/51692829565) |
| [emulator-native-audit-android.json](emulator-native-audit-android.json) | the same emulator | the same run |
| [redroid-live-notes.json](redroid-live-notes.json) | ReDroid, API 35, agent installed by the test | [ReDroid](https://github.com/edufelip/ashnazg/actions/runs/51692829393) |
| [redroid-preinstalled-live-notes.json](redroid-preinstalled-live-notes.json) | ReDroid, API 35, agent built into the image | the same run |

Each `live-notes.json` says `passed` because every healthy journey passed and every deliberate defect was caught for the expected reason. `mismatches` and `not_run` are empty. The audit says `issues_found` on purpose: two fixture screens have a missing label.

The files are copies of the run artifacts with only the formatting changed. The three `live-notes.json` files reached the same decisions. They differ only in how long each check took, one random operation ID, and the details of the app processes. This does not cover a physical device, a real network change or a process that Android ended because it ran out of memory.
