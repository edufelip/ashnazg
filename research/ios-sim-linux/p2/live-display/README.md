# Live display

Paths below use `$R` for the absolute path of your private `ios-sim-linux` research directory. Expand it on the host before passing a path to the guest.

The v2 `fb.shm` file is 25,506,880 bytes: a 64-byte header followed by two 12,753,408-byte BGRA frame slots. Header layout uses little-endian x86-64 fields: `magic` (u64, offset 0), `version,width,height,stride,pixel_format,active_slot` (u32, offsets 8..28), `seq` (u64, offset 32), `timestamp_ns` (u64, offset 40), and 16 reserved bytes. Magic is the eight-byte sequence `SFBLIVE2`; format is BGRA (`0x42475241`). Geometry is 1206×2622, stride 4864. The writer copies into the inactive slot, writes timestamp and active slot, then increments `seq` with a release store. Readers check `seq` and active slot before and after copying.

Set `SFB_LIVE_SHM` in the simulator guest environment to a path visible to both backboardd and Linux, for example `/Volumes/SystemRoot$R/p2/run/fb.shm`. The directory must already exist and be writable by the simulator process. Keep it on a shared `/` mount, not `/mnt/nvme-work`. `SFB_HID_PIPE` is the append-only JSONL touch-command file consumed by the next `SimulatorHID` stand-in step; it defaults to `run/hid.pipe`.

Run from this directory:

```sh
python3 viewer.py --shm run/fb.shm --hid-pipe run/hid.pipe
python3 ctl.py --shm run/fb.shm --hid-pipe run/hid.pipe status
python3 ctl.py --shm run/fb.shm screenshot /tmp/current.png
python3 ctl.py --hid-pipe run/hid.pipe tap 201 437
python3 ctl.py --hid-pipe run/hid.pipe swipe 201 700 201 200 400
```

`ctl.py` posts to the viewer when it is listening and otherwise appends to the JSONL file directly (it never creates a missing `hid.pipe`; `run-sim.sh` owns it). The browser sends the same validated JSON command to `/input/touch`. A touch line is one compact JSON object with `phase` (`began`, `moved`, `ended`) and logical point coordinates `x`/`y` in 0..402 and 0..874; `hid/SimulatorHID.m` consumes it. `POST /input/*` requires `Content-Type: application/json` and, on a loopback bind, a loopback `Host` and same-origin (or absent) `Origin`.

## One-command launcher: `p2/run-sim.sh`

`../run-sim.sh` boots Darling, starts this viewer, installs/launches an app, and keeps the session
alive until Ctrl+C. It is the session runner; the manual `viewer.py`/`ctl.py` commands above assume
a simulator is already booted.

```sh
../run-sim.sh                          # boot + P2TouchProbe-no-dl.app
../run-sim.sh --no-app                 # boot to SpringBoard only
../run-sim.sh --label work --port 9000
../run-sim.sh --app /path/to/Other.app # bundle id is read from <app>/Info.plist
```

| Flag | Default | Meaning |
| --- | --- | --- |
| `-h`, `--help` | | Print usage and exit; no lock, file or Darling touched. |
| `--port <N>` | `8765` | Viewer HTTP port. |
| `--host <addr>` | `127.0.0.1` | Viewer bind address. |
| `--label <name>` | `live` | `[a-zA-Z0-9_-]+`; device `s2-<name>`, logs `session-<name>`. |
| `--app <path.app>` | `p2/build/x86_64/P2TouchProbe-no-dl.app` | App to install and launch. |
| `--no-app` | | Skip install/launch, leave SpringBoard up. |

One session at a time: it takes `a5/darling-run.lock` with `flock -n` and refuses to start if
`p2/run/{fb.shm,hid.pipe}` or a stale `s2-<label>` device clone exists. The prefix and logs live on
NVMe under `/mnt/nvme-work/ios-sim-linux-tmp/p2/session-<label>`; only `fb.shm`/`hid.pipe` stay in
`p2/run`, because the guest reaches them as `/Volumes/SystemRoot/...`.

### Controls

In the browser at the viewer URL: click the screen, then type. Printable keys, Enter, Tab and
Backspace go through as HID text; Esc sends Escape. The "quick type" box sends a whole line on
Enter. The side panel shows frame number, fps and frame age. Headless equivalents:

```sh
ctl.py --shm ../run/fb.shm --hid-pipe ../run/hid.pipe status
ctl.py --shm ../run/fb.shm --hid-pipe ../run/hid.pipe tap 201 437
ctl.py --shm ../run/fb.shm --hid-pipe ../run/hid.pipe screenshot /tmp/frame.png
curl -s -X POST http://127.0.0.1:8765/input/text -H 'Content-Type: application/json' -d '{"text":"hello\n"}'
```

Ctrl+C (or SIGTERM) stops the viewer, runs `darling shutdown`, removes `fb.shm`/`hid.pipe`, the
device clone and the NVMe prefix. Logs (`viewer.log`, `tool.stdout`, `health.txt`, `ready.txt`,
`simhid.log`, `session.txt`) stay in the session dir for the next run to overwrite.

`sfb/build-macos.sh` builds the Mach-O shim on the Mac worker using Xcode's `xcrun clang`; use `SFB_TARGET=iphonesimulator` (default) or `SFB_TARGET=macos`. Linux cannot produce the final signed/SDK-linked Apple platform dylib from the currently available local SDK state. The existing A7 stand-in source and its runtime observations are documented in `../CHECKPOINTS.md` and the parent `a7/display/CHECKPOINTS.md`.
