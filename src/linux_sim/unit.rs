use std::{
    collections::HashMap,
    env, fs,
    io::ErrorKind,
    path::Path,
    process::{Command, Output},
    thread,
    time::{Duration, Instant},
};

use anyhow::{Context, Result, bail, ensure};

const PREFIX: &str = "ashnazg-linux-sim-";
const SUFFIX: &str = ".service";
const CGROUP_ROOT: &str = "/sys/fs/cgroup";
const STOP_WAIT: Duration = Duration::from_secs(55);
const SIM_ENV: &[&str] = &[
    "PATH",
    "M_OUT",
    "W",
    "LAUNCHER_ROOT",
    "SETTLE",
    "APP_TIMEOUT",
    "CK14_HOLD",
    "CK13_MSGID",
    "IOS_SIM_DISABLE_DICTATION",
    "IOS_SIM_CONFIGD",
    "DSERVER_LOG_LEVEL",
    "DSERVER_LOG_CATEGORIES",
];

#[derive(Debug)]
pub(super) struct Unit(String);

#[derive(Debug, PartialEq)]
pub(super) enum Status {
    Gone,
    Running(u32),
    Draining,
}

struct Snapshot {
    loaded: bool,
    status: Status,
}

impl Unit {
    pub(super) fn new() -> Result<Self> {
        let uuid = fs::read_to_string("/proc/sys/kernel/random/uuid")
            .context("cannot read a Linux simulator unit UUID")?;
        Self::parse(&format!("{PREFIX}{}{SUFFIX}", uuid.trim().replace('-', "")))
    }

    pub(super) fn parse(name: &str) -> Result<Self> {
        let id = name
            .strip_prefix(PREFIX)
            .and_then(|name| name.strip_suffix(SUFFIX))
            .context("invalid Linux simulator unit name")?;
        ensure!(
            id.len() == 32
                && id
                    .bytes()
                    .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f')),
            "invalid Linux simulator unit name"
        );
        Ok(Self(name.to_owned()))
    }

    pub(super) fn name(&self) -> &str {
        &self.0
    }

    fn description(&self) -> String {
        format!("Ashnazg Linux Simulator {}", self.name())
    }

    pub(super) fn launch(&self, root: &Path, args: &super::StartArgs, log: &Path) -> Result<()> {
        let state = log
            .parent()
            .context("simulator log has no state directory")?
            .canonicalize()
            .context("cannot resolve simulator state directory")?;
        let cli = std::process::id();
        let stat = process_stat(cli)?;
        let cli_fields: Vec<_> = stat.split_whitespace().collect();
        let owner_id = if args.label.starts_with("ci-canary-") {
            let parent = cli_fields[1].parse::<u32>()?;
            ensure!(parent > 1, "canary owner has already exited");
            Some(parent)
        } else if env::var_os("SSH_CONNECTION").is_some() {
            Some(cli_fields[3].parse::<u32>()?).filter(|pid| *pid != cli)
        } else {
            None
        };
        let owner = owner_id
            .map(|pid| {
                let stat = process_stat(pid)?;
                Ok::<_, anyhow::Error>(format!("{pid}:{}", start_time(&stat)?))
            })
            .transpose()?
            .unwrap_or_default();
        let log = log
            .canonicalize()
            .with_context(|| format!("cannot resolve simulator log {}", log.display()))?;
        let log = log.to_str().context("simulator log path must be UTF-8")?;
        let mut command = Command::new("systemd-run");
        // run-sim.sh gives R priority over the script path. A caller or the
        // user manager may have inherited a different backend checkout.
        command
            .env("R", root)
            .args([
                "--setenv=R",
                "--user",
                "--quiet",
                "--collect",
                "--same-dir",
                "--expand-environment=no",
                "--service-type=exec",
                "--slice=app.slice",
            ])
            .arg(format!("--unit={}", self.name()))
            .arg(format!("--description={}", self.description()))
            .args([
                "-p",
                "KillMode=mixed",
                "-p",
                "KillSignal=SIGINT",
                "-p",
                "TimeoutStopSec=45s",
                "-p",
            ])
            // The transient D-Bus property takes the literal path. systemd
            // escapes percent signs when it writes the transient unit file.
            .arg(format!("StandardOutput=append:{log}"))
            .args(["-p", "StandardError=inherit"]);
        for key in SIM_ENV {
            if env::var_os(key).is_some() {
                command.arg(format!("--setenv={key}"));
            }
        }
        let output = command
            .args(["--", "python3", "-I", "-c", include_str!("owner.py")])
            .arg(self.name())
            .arg(state.join("session.json"))
            .arg(format!("{cli}:{}", start_time(&stat)?))
            .arg(owner)
            .args(super::start_argv(root, args))
            .output()
            .context("cannot execute systemd-run")?;
        ensure!(
            output.status.success(),
            "{}",
            command_error("systemd-run", &output)
        );
        Ok(())
    }

    pub(super) fn status(&self) -> Result<Status> {
        Ok(self.snapshot()?.status)
    }

    pub(super) fn stop(&self) -> Result<()> {
        let deadline = Instant::now() + STOP_WAIT;
        let snapshot = self.snapshot()?;
        if snapshot.status == Status::Gone {
            return Ok(());
        }

        if snapshot.loaded {
            let output = self.systemctl(&["--no-block", "stop"])?;
            if !output.status.success() {
                let disappeared = format!(
                    "Failed to stop {}: Unit {} not loaded.",
                    self.name(),
                    self.name()
                );
                ensure!(
                    String::from_utf8_lossy(&output.stderr).trim() == disappeared
                        && !self.snapshot()?.loaded,
                    "{}",
                    command_error("systemctl stop", &output)
                );
            }
        }

        while Instant::now() < deadline {
            if self.status()? == Status::Gone {
                return Ok(());
            }
            thread::sleep(Duration::from_millis(200));
        }
        bail!("simulator unit {} did not drain", self.name())
    }

    fn systemctl(&self, args: &[&str]) -> Result<Output> {
        Command::new("timeout")
            .args(["--kill-after=1s", "5s", "systemctl", "--user", "--no-pager"])
            .args(args)
            .args(["--", self.name()])
            .env("LC_ALL", "C")
            .output()
            .context("cannot execute bounded systemctl command")
    }

    fn snapshot(&self) -> Result<Snapshot> {
        let output = self.systemctl(&[
            "--all",
            "--property=Id,LoadState,ActiveState,MainPID,Description,ControlGroup",
            "show",
        ])?;
        ensure!(
            output.status.success(),
            "{}",
            command_error("systemctl show", &output)
        );
        let properties =
            std::str::from_utf8(&output.stdout).context("systemctl show returned invalid UTF-8")?;
        let cgroup = self.cgroup_path()?;
        self.read_snapshot(properties, &cgroup, || {
            let root = Path::new(CGROUP_ROOT);
            fs::metadata(root.join("cgroup.controllers")).context("cgroup v2 is unavailable")?;
            cgroup_populated(&root.join(cgroup.trim_start_matches('/')))
        })
    }

    fn cgroup_path(&self) -> Result<String> {
        #[cfg(unix)]
        {
            // SAFETY: getuid has no preconditions.
            let uid = unsafe { libc::getuid() };
            Ok(format!(
                "/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/{}",
                self.name()
            ))
        }
        #[cfg(not(unix))]
        bail!("Linux simulator units require Linux")
    }

    fn read_snapshot(
        &self,
        properties: &str,
        expected_cgroup: &str,
        populated: impl FnOnce() -> Result<bool>,
    ) -> Result<Snapshot> {
        let mut values = HashMap::new();
        for line in properties.lines() {
            let (key, value) = line.split_once('=').context("invalid systemctl property")?;
            ensure!(
                values.insert(key, value).is_none(),
                "duplicate systemctl property {key}"
            );
        }
        let get = |key| {
            values
                .get(key)
                .copied()
                .with_context(|| format!("missing systemctl property {key}"))
        };

        ensure!(get("Id")? == self.name(), "unexpected simulator unit ID");
        let loaded = match get("LoadState")? {
            "loaded" => true,
            "not-found" => false,
            state => bail!("unexpected simulator unit load state {state}"),
        };
        if loaded {
            ensure!(
                get("Description")? == self.description(),
                "unexpected description for simulator unit {}",
                self.name()
            );
        }
        let cgroup = get("ControlGroup")?;
        ensure!(
            cgroup.is_empty() || cgroup == expected_cgroup,
            "unexpected cgroup for simulator unit {}",
            self.name()
        );
        let active = get("ActiveState")?;
        let pid = get("MainPID")?
            .parse::<u32>()
            .context("invalid simulator MainPID")?;
        ensure!(
            loaded || (active == "inactive" && pid == 0),
            "inconsistent unloaded simulator unit state"
        );

        let status = if active == "active" && pid != 0 {
            Status::Running(pid)
        } else if matches!(active, "inactive" | "failed") && pid == 0 && !populated()? {
            Status::Gone
        } else {
            Status::Draining
        };
        Ok(Snapshot { loaded, status })
    }
}

fn process_stat(pid: u32) -> Result<String> {
    ensure!(pid > 0, "invalid simulator owner PID");
    let stat = fs::read(format!("/proc/{pid}/stat")).context("cannot read simulator owner stat")?;
    // The command name can contain spaces, parentheses and non-UTF-8 bytes.
    let end = stat
        .iter()
        .rposition(|byte| *byte == b')')
        .context("invalid process stat")?;
    let fields = std::str::from_utf8(&stat[end + 1..]).context("invalid process stat fields")?;
    ensure!(
        fields.split_whitespace().count() >= 20,
        "incomplete process stat"
    );
    Ok(fields.to_owned())
}

fn start_time(stat: &str) -> Result<&str> {
    stat.split_whitespace()
        .nth(19)
        .context("missing process start time")
}

fn cgroup_populated(cgroup: &Path) -> Result<bool> {
    let events = cgroup.join("cgroup.events");
    let data = match fs::read_to_string(&events) {
        Ok(data) => data,
        Err(error) if error.kind() == ErrorKind::NotFound => match fs::symlink_metadata(cgroup) {
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(false),
            Err(error) => {
                return Err(error).with_context(|| format!("cannot inspect {}", cgroup.display()));
            }
            Ok(_) => bail!("missing {}", events.display()),
        },
        Err(error) => {
            return Err(error).with_context(|| format!("cannot read {}", events.display()));
        }
    };
    parse_population(&data).with_context(|| format!("invalid {}", events.display()))
}

fn parse_population(data: &str) -> Result<bool> {
    // cgroup v2 reports population recursively, including all child cgroups.
    let mut fields = data
        .lines()
        .filter_map(|line| line.strip_prefix("populated "));
    let populated = match fields.next() {
        Some("0") => false,
        Some("1") => true,
        _ => bail!("invalid or missing populated field"),
    };
    ensure!(fields.next().is_none(), "duplicate populated field");
    Ok(populated)
}

fn command_error(command: &str, output: &Output) -> String {
    format!(
        "{command} failed ({}): {}",
        output.status,
        String::from_utf8_lossy(&output.stderr).trim()
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    const NAME: &str = "ashnazg-linux-sim-0123456789abcdef0123456789abcdef.service";

    #[test]
    fn unit_names_are_exact() {
        assert_eq!(Unit::parse(NAME).unwrap().name(), NAME);
        for invalid in [
            "ashnazg-linux-sim-0123456789ABCDEF0123456789ABCDEF.service",
            "ashnazg-linux-sim-0123456789abcdef.service",
            "ashnazg-linux-sim-0123456789abcdef0123456789abcdef.scope",
            "../ashnazg-linux-sim-0123456789abcdef0123456789abcdef.service",
        ] {
            assert!(Unit::parse(invalid).is_err(), "{invalid}");
        }
    }

    #[test]
    fn status_checks_marker_and_waits_for_residual_processes() {
        let unit = Unit::parse(NAME).unwrap();
        let snapshot = |load, active, pid, description: &str, populated| {
            unit.read_snapshot(
                &format!("Id={NAME}\nLoadState={load}\nActiveState={active}\nMainPID={pid}\nDescription={description}\nControlGroup=\n"),
                "/expected",
                || Ok(populated),
            )
            .map(|snapshot| snapshot.status)
        };
        let description = unit.description();
        assert_eq!(
            snapshot("loaded", "active", 42, &description, true).unwrap(),
            Status::Running(42)
        );
        assert_eq!(
            snapshot("loaded", "deactivating", 0, &description, false).unwrap(),
            Status::Draining
        );
        assert_eq!(
            snapshot("not-found", "inactive", 0, "", true).unwrap(),
            Status::Draining
        );
        assert_eq!(
            snapshot("not-found", "inactive", 0, "", false).unwrap(),
            Status::Gone
        );
        assert!(snapshot("loaded", "inactive", 0, "unrelated", false).is_err());
    }

    #[test]
    fn cgroup_population_requires_a_single_valid_field() {
        assert!(!parse_population("populated 0\nfrozen 0\n").unwrap());
        assert!(parse_population("populated 1\nfrozen 0\n").unwrap());
        for malformed in ["", "populated 2", "populated 0\npopulated 1"] {
            assert!(parse_population(malformed).is_err());
        }
    }
}
