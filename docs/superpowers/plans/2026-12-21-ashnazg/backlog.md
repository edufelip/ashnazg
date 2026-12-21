# Ashnazg improvement register

[Implementation plan](../2026-12-21-ashnazg.md) · [Verification policy](evidence.md)

The [dated implementation audit](../../../evidence/2026-12-21-waves/audit.md) maps each ID to its current status, focused check and remaining work. The [verification record](../../../evidence/2026-12-21-waves/README.md) links the device receipts and negative controls.

The numbers match the original 80 ideas. Follow the linked ID for implementation steps. Read the Needs column as prerequisite decisions or interfaces. For optional backends a recorded negative decision can satisfy a research dependency, never a functional test. A skipped dependency cannot unlock a feature that needs its behavior.

W is the earliest rollout wave. The two-letter estimate gives impact (H high, M medium) and effort (S small, M medium, L large). Effort is relative, including tests and documentation. Infrastructure qualification time is separate. Mark a row complete only after adding its evidence link or a dated decision to defer a conditional experiment.

## Implementation order within each wave

Start with the leftmost group. An arrow separates groups that depend on earlier work in the same wave. Within a group, parallelize by file ownership. An individual task can start when its own prerequisites are satisfied. IDs are listed once here in dependency order and once below by topic.

| Wave | Count | Groups in integration order |
|---|---|---|
| 0 | 8 | I02, I26, I33, I41, I67, I69 → I17 → I57 |
| 1 | 14 | I03, I04, I05, I19, I22, I27, I28, I34, I48, I59 → I07, I12, I44 → I31 |
| 2 | 18 | I01, I06, I08, I10, I23, I42, I47, I58, I60, I62 → I18, I20, I21, I25, I37, I61, I65 → I09 |
| 3 | 16 | I11, I13, I15, I24, I29, I30, I38, I43, I45, I51, I52, I53, I68 → I14, I36, I46 |
| 4 | 10 | I16, I35, I39, I49, I54, I63, I66, I70, I75 → I40 |
| 5 | 11 | I32, I50, I55, I56, I64, I71, I72, I73, I74, I76, I77 |
| 6 | 3 | I78, I79, I80 |

## Session ownership

| ID | W | Needs | Estimate | Deliverable | Acceptance check |
|---|---|---|---|---|---|
| [I01](sessions.md#i01) | 2 | I02, I27, I33 | HS | Explain the plan before startup | A blocked build or capability returns its reason without a device call. |
| [I02](sessions.md#i02) | 0 | — | HM | Bind a session to an owner and worktree | Two agents in one directory keep separate counters for 100 operations each. |
| [I03](sessions.md#i03) | 1 | I02 | HM | Allocate host ports atomically | Four overlapping launches either bind disjoint endpoints or fail cleanly. |
| [I04](sessions.md#i04) | 1 | I02 | HM | Protect writable state and credentials | Other workers see no synthetic account, clipboard, token or file markers. |
| [I05](sessions.md#i05) | 1 | I02, I26 | HS | Fence every action by generation | A delayed old tap is refused even when node IDs repeat. |
| [I06](sessions.md#i06) | 2 | I03, I04, I05, I31 | HM | Isolate Metro, mocks, ports and data | Branches with different banners never load each other’s bundle. |
| [I07](sessions.md#i07) | 1 | I02, I04 | HM | Recover abandoned workers by ownership | A reused PID and unrelated sentinel survive recovery. |
| [I08](sessions.md#i08) | 2 | I03, I05, I07 | MS | Expose owner, expiry, renew and drain | A single targeted drain leaves sibling leases active. |

## Warm starts

| ID | W | Needs | Estimate | Deliverable | Acceptance check |
|---|---|---|---|---|---|
| [I09](pool.md#i09) | 2 | I05, I07, I08, I10, I12, I19, I20, I23, I31 | HM | Hold a clean ReDroid worker ready | Compare request to verified app state against cold including refill. |
| [I10](pool.md#i10) | 2 | I04, I07, I12, I31 | HM | Create stopped, signed-out templates | A clean clone passes sentinels and the original digest is unchanged. |
| [I11](pool.md#i11) | 3 | I10 | HM | Clone writable state economically | Both clone and copy paths isolate writes and report actual bytes. |
| [I12](pool.md#i12) | 1 | I02, I04 | HS | Name the reset boundary | Restart, clear, clone and fresh boot yield the expected persistence matrix. |
| [I13](pool.md#i13) | 3 | I09, I10, I07 | HM | Replenish and quarantine | A forced cleanup failure makes a slot unavailable. |
| [I14](pool.md#i14) | 3 | I05, I08, I13 | MS | Reconnect the same owner by opt-in | Default EOF still cleans up. Reconnect expires and rejects another owner. |
| [I15](pool.md#i15) | 3 | I10, I33, I37 | MM | Pre-stage verified app and assets | A changed digest invalidates the affected cache entry. |
| [I16](pool.md#i16) | 4 | I13, I19, I61 | MM | Shrink idle capacity | Pressure retires only unleased capacity and exposes reacquisition cost. |

## Scheduling

| ID | W | Needs | Estimate | Deliverable | Acceptance check |
|---|---|---|---|---|---|
| [I17](scheduler.md#i17) | 0 | I69 | HM | Plan split and repeat separately | Eight inputs at four workers yield eight or 32 exact identities. |
| [I18](scheduler.md#i18) | 2 | I17, I22, I23 | HM | Dispatch the longest eligible case | A 9,8,1,1,1 fixture finishes in 10 simulated units on two workers. |
| [I19](scheduler.md#i19) | 1 | I02 | HM | Limit admissions by observed headroom | Missing pressure data or a competing build prevents extra boots. |
| [I20](scheduler.md#i20) | 2 | I19, I23 | MS | Stagger startup bursts | One boot runs while a second healthy worker continues taking cases. |
| [I21](scheduler.md#i21) | 2 | I19, I23 | MS | Reserve interactive capacity | An interactive request can start during CI without evicting a worker. |
| [I22](scheduler.md#i22) | 1 | I17 | HM | Lock exclusive resources | Cases sharing an account serialize while unrelated ones overlap. |
| [I23](scheduler.md#i23) | 2 | I07, I19, I22 | MM | Coordinate independent invocations | Two projects share a cap and both advance. |
| [I24](scheduler.md#i24) | 3 | I18, I60 | MM | Rebalance pending work with history | A stalled worker changes upcoming assignments only. |

## Android backends

| ID | W | Needs | Estimate | Deliverable | Acceptance check |
|---|---|---|---|---|---|
| [I25](android.md#i25) | 2 | I01, I05, I26, I27, I28, I33, I44 | HM | Add Google APKSim behind a capability check | A trusted local fixture passes semantic and pixel checks without the guest APK. |
| [I26](android.md#i26) | 0 | — | HM | Separate runtime and UI interfaces | Legacy stdio and HTTP tool contracts remain compatible. |
| [I27](android.md#i27) | 1 | I26, I33 | HS | Advertise verified capabilities | Unknown engine versions are experimental and unsupported operations explain why. |
| [I28](android.md#i28) | 1 | I02, I26 | HS | Require host-execution trust | Remote, implicit or untrusted artifact launches fail before execution. |
| [I29](android.md#i29) | 3 | I25, I28, I58 | HM | Evaluate independent aglose APKSim | Report separate outcomes on the same pinned workload and host. |
| [I30](android.md#i30) | 3 | I05, I19, I23, I60 | HM | Benchmark optimized Android Emulator | One and four read-only instances report restore time, leakage and footprint. |
| [I31](pool.md#i31) | 1 | I03, I04, I07 | HM | Give each ReDroid guest private Binderfs | Service lookup and input on a sibling survive one guest stopping. |
| [I32](pool.md#i32) | 5 | I36, I58, I61 | MM | Measure a lean guest profile | Each removed service has declared impact and a measured saving or revert. |

## Application compatibility

| ID | W | Needs | Estimate | Deliverable | Acceptance check |
|---|---|---|---|---|---|
| [I33](android.md#i33) | 0 | — | HS | Inspect APK compatibility offline | Detect the native 128 MiB limit and ABI coverage before acquisition. |
| [I34](android.md#i34) | 1 | I33 | HS | Recommend single-ABI builds | Verify the signed output size and native modules against the estimate. |
| [I35](android.md#i35) | 4 | I34, I36 | HM | Negotiate larger streamed installs if needed | Old peers fail safely. Bounded streaming survives bad hashes and cancellation. |
| [I36](android.md#i36) | 3 | I06, I25, I37, I38, I42, I57 | HM | Qualify progressively harder apps | Locate the first failing layer from Views through Expo and unchanged Meer. |
| [I37](android.md#i37) | 2 | I06, I33, I48 | HS | Prove the intended JS bundle loaded | Wrong branch, stale assets and absent Metro fail readiness. |
| [I38](android.md#i38) | 3 | I25, I27 | HM | Record simulated dependencies | A returned location fix cannot satisfy a permission-dialog check. |
| [I39](android.md#i39) | 4 | I36, I38, I42 | HM | Check native integration behavior | Separate map pixels, native crashes, OS links and lifecycle outcomes. |
| [I40](android.md#i40) | 4 | I36, I39, I58 | MM | Version the compatibility history | An engine upgrade identifies exactly which verified journeys changed. |

## Agent controls

| ID | W | Needs | Estimate | Deliverable | Acceptance check |
|---|---|---|---|---|---|
| [I41](controls.md#i41) | 0 | — | HS | Instrument guest action phases | Lookup, geometry, input, wait, snapshot and host time are separable. |
| [I42](controls.md#i42) | 2 | I41, I44, I48 | HM | Act once and await a predicate | A tap succeeds only on verified state and an expired deadline stays uncertain. |
| [I43](controls.md#i43) | 3 | I41, I42 | HM | Reuse observed geometry safely | Moving, obscured or recycled nodes invalidate the earlier observation. |
| [I44](controls.md#i44) | 1 | I05, I41 | HS | Make dispatch certainty explicit | A lost reply never creates a second tap or confirmed success. |
| [I45](controls.md#i45) | 3 | I05, I42 | MM | Return incremental semantic changes | Applying a diff reproduces the canonical tree, including removals. |
| [I46](controls.md#i46) | 3 | I45 | MS | Limit model context per response | Measure bytes and targeting accuracy with long lists and truncation. |
| [I47](controls.md#i47) | 2 | I05, I41 | MM | Scope selectors to a container | Two Save buttons resolve only with a unique intended ancestor. |
| [I48](controls.md#i48) | 1 | I26, I41 | HM | Wait on UI events with a bounded recheck | A missed event still detects the predicate within its deadline. |

## Developer experience

| ID | W | Needs | Estimate | Deliverable | Acceptance check |
|---|---|---|---|---|---|
| [I49](experience.md#i49) | 4 | I08, I52 | HM | Display a local worker grid | Find the failing session by owner, branch, step and frame. |
| [I50](experience.md#i50) | 5 | I05, I49 | MM | Hand control to a human | Agent input is fenced until an explicit resume and fresh snapshot. |
| [I51](experience.md#i51) | 3 | I01, I05, I08, I28, I37, I42, I69 | MS | Open a trusted app in one command | Return the verified first selector, backend and lease. |
| [I52](experience.md#i52) | 3 | I41, I44, I57 | HM | Keep a bounded flight recorder | A synthetic crash retains the triggering step without disclosing test secrets. |
| [I53](controls.md#i53) | 3 | I05, I41 | MS | Crop around a target with frame identity | Crop coordinates map back to the correct full frame. |
| [I54](experience.md#i54) | 4 | I42, I52, I69 | HM | Generate deterministic regression flows | Replay a clean successful recording without model calls or embedded credentials. |
| [I55](experience.md#i55) | 5 | I54, I58 | MM | Compare base and branch side by side | Report the first divergent predicate with both retained views. |
| [I56](experience.md#i56) | 5 | I54, I58 | MM | Run layout and accessibility variations | A seeded clipped or missing control is caught with screenshots. |

## Verification and CI

| ID | W | Needs | Estimate | Deliverable | Acceptance check |
|---|---|---|---|---|---|
| [I57](evidence.md#i57) | 0 | I17 | HS | Reject incomplete assertion sets | Missing, duplicate, unknown or skipped assertions prevent green. |
| [I58](evidence.md#i58) | 2 | I27, I57, I59 | HM | Compare fast and reference outcomes | A fast false pass suspends the affected route. |
| [I59](evidence.md#i59) | 1 | I57 | HS | Keep first attempts separate | An explicit rerun never overwrites a failure. |
| [I60](evidence.md#i60) | 2 | I17, I57, I59 | HM | Measure verified work over the full run | First result, makespan, teardown and refill share one defined clock. |
| [I61](evidence.md#i61) | 2 | I60 | HM | Account for shared host resources | Shared processes count once. Missing samples remain unknown. |
| [I62](evidence.md#i62) | 2 | I57, I59 | MS | Write JUnit and JSON evidence | An omitted shard reports its case IDs and a nonzero verdict. |
| [I63](evidence.md#i63) | 4 | I07, I13, I18, I23, I62 | HM | Inject interruption and recovery faults | Failed reset or stale reply cannot affect another session. |
| [I64](evidence.md#i64) | 5 | I58, I62, I63 | MM | Audit change-based case selection | A missed regression restores full mode and adds a case. |

## iOS on Linux

| ID | W | Needs | Estimate | Deliverable | Acceptance check |
|---|---|---|---|---|---|
| [I65](ios.md#i65) | 2 | I08, I26, I67 | MS | Unify platform session status | Both status reports include owner, build, readiness, reserve and cleanup. |
| [I66](ios.md#i66) | 4 | I07, I19, I23, I65, I67 | HM | Evaluate the pinned x86Sim pool privately | Erase, reacquire and verify one member before attempting two. |
| [I67](ios.md#i67) | 0 | — | HS | Keep interactive reuse out of qualification | A warm or pooled result cannot enter a fresh-device cohort. |
| [I68](ios.md#i68) | 3 | I05, I26, I65, I69 | HM | Bridge Linux iOS controls into MCP | A signed-out flow passes by selector with explicit unsupported errors. |
| [I69](ios.md#i69) | 0 | — | MM | Define portable flow intent | Platform-specific selectors preserve the same assertion IDs. |
| [I70](ios.md#i70) | 4 | I04, I67 | HM | Share verified immutable artifacts | JS-only change reuses a base. Native change refuses it. |
| [I71](ios.md#i71) | 5 | I58, I68, I69 | HM | Prove actual map movement | Static and blank controls fail. Landmarks move after a verified pan. |
| [I72](ios.md#i72) | 5 | I36, I67, I68, I69 | MM | Extend signed-out profiles across platforms | Each app keeps separate assertions, builds and qualification history. |

## Exploratory work

| ID | W | Needs | Estimate | Deliverable | Acceptance check |
|---|---|---|---|---|---|
| [I73](pool.md#i73) | 5 | I09, I41, I42, I61 | HM | Evaluate activity-driven display rates | Verify mode acknowledgement, lower idle CPU and fresh input frames. |
| [I74](experience.md#i74) | 5 | I49, I52, I53 | MM | Pace viewers independently | Reduce viewer traffic without delaying semantic actions. |
| [I75](experience.md#i75) | 4 | I06, I18, I52, I69 | HM | Branch deterministic mock scenarios | Normal, slow, empty and error cases run with independent data and clocks. |
| [I76](experience.md#i76) | 5 | I11, I54, I75 | HM | Branch from a verified checkpoint | Two paths share a starting assertion and no writes. |
| [I77](experience.md#i77) | 5 | I54, I69 | MM | Map observed screen transitions | A loop is deduplicated and unvisited actions retain provenance. |
| [I78](experience.md#i78) | 6 | I52, I54, I75, I77 | HM | Minimize reproducible failures | A shorter clean-state replay preserves the original failure signature. |
| [I79](experience.md#i79) | 6 | I55, I56, I68, I69 | MM | Compare behavior across platforms | A missing action fails while approved layout differences pass. |
| [I80](../2026-12-21-ashnazg.md#i80) | 6 | I29, I30, I32, I39, I40, I58, I61 | HL | Decide whether to build an owned runtime | Require a recurring uncovered workload and a bounded prototype beating the best eligible approach. |
