# p3/net: Darling networking patches and DNS-SD shim

Patches that give the simulator working networking under Darling, the host-side
DNS-SD shim, and the scripts that run probes against a staged
`libsystem_kernel.dylib`. Results are in `../../REPORT.md` (P3).

## Patch apply order

Apply in this order on a clean Darling tree (base commit
`09c2b834dd69a5a7faedfe7da2bcb2e1648ec89b`). Each patch's hunks are relative
to the tree the previous patches produced, so the order matters.

| # | Patch | Run from | Strip | What it does |
|---|-------|----------|-------|--------------|
| 1 | `pf-route-rtm-get.patch` | Darling root | `-p1` | `PF_ROUTE` sockets answering `RTM_GET` / `RTM_GET_SILENT` from `/proc/net/route` (`routesock.c`), wired into `socket`, `close`, `dup`, `dup2`, `write`. |
| 2 | `libkqueue-unconnected-hup.patch` | Darling root | `-p1` | `EVFILT_READ` / `EVFILT_WRITE` drop Linux's `EPOLLHUP` on a never-connected TCP socket. Adds `KNFL_HUP_EDGE`. |
| 3 | `libkqueue-evfilter-sock.patch` | `src/external/libkqueue` | `-p1` | `EVFILT_SOCK` (`NOTE_CONNECTED` and the other `NOTE_*` fflags). Adds `KNFL_SOCK_CONNECTED`. |

```sh
cd <darling>
patch -p1 < <repo>/research/ios-sim-linux/p3/net/pf-route-rtm-get.patch
patch -p1 < <repo>/research/ios-sim-linux/p3/net/libkqueue-unconnected-hup.patch
(cd src/external/libkqueue && \
  patch -p1 < <repo>/research/ios-sim-linux/p3/net/libkqueue-evfilter-sock.patch)
```

Patches 2 and 3 both change `src/external/libkqueue/src/common/private.h` and
`src/linux/write.c`. Patch 3 does not apply cleanly without patch 2.

## DNS-SD shim

`mdns_shim.py --socket <path>` serves Apple's dnssd_ipc v1 protocol on a Unix
socket (mode 0600) and answers from the host resolver. Tests:

```sh
python3 -m unittest discover -s research/ios-sim-linux/p3/net -p 'test_*.py' -v
```

## Scripts

`run-staged.sh` and `run-staged-mdns.sh` (here) and `../net-probe/*.sh` take
the research root from `R`. By default `R` is two levels above the script's
folder. The Darling tree (`a3/local-darling`), the runtime and the run lock are
not in git, so when you run from a repo checkout, set `R` to the research
folder that has them, for example `R=$HOME/research/ios-sim-linux`.
