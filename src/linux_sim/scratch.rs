use std::{
    fs::{self, File, Metadata, TryLockError},
    io::ErrorKind,
    path::{Path, PathBuf},
};

use anyhow::{Context, Result, bail, ensure};

use super::{Unit, validate_label};

const MARKER: &str = ".ashnazg-owner";
const SHARED_FILES: [&str; 4] = ["fb.shm", "hid.pipe", "mDNSResponder", "session.env"];

pub(super) fn check_unrecorded(root: &Path) -> Result<()> {
    for name in SHARED_FILES.into_iter().chain([MARKER]) {
        match fs::symlink_metadata(root.join("p2/run").join(name)) {
            Err(error) if error.kind() == ErrorKind::NotFound => continue,
            Err(error) => {
                return Err(error).context("cannot inspect the previous simulator session");
            }
            Ok(_) => bail!(
                "untracked simulator files remain (p2/run/{name}). Verify the previous session and its files before starting another simulator"
            ),
        }
    }
    Ok(())
}

fn metadata(path: &Path) -> Result<Option<Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(metadata) => {
            ensure!(
                !metadata.is_symlink(),
                "unexpected symlink at {}",
                path.display()
            );
            Ok(Some(metadata))
        }
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error).with_context(|| format!("cannot inspect {}", path.display())),
    }
}

fn directory(path: &Path) -> Result<bool> {
    let Some(metadata) = metadata(path)? else {
        return Ok(false);
    };
    ensure!(
        metadata.is_dir(),
        "expected a directory at {}",
        path.display()
    );
    Ok(true)
}

fn read_regular(path: &Path) -> Result<Option<String>> {
    let Some(metadata) = metadata(path)? else {
        return Ok(None);
    };
    ensure!(
        metadata.is_file(),
        "expected a regular file at {}",
        path.display()
    );
    fs::read_to_string(path)
        .with_context(|| format!("cannot read {}", path.display()))
        .map(Some)
}

fn owner(marker: &str) -> Result<(Unit, &str)> {
    let (unit, label) = marker
        .strip_suffix('\n')
        .and_then(|text| text.split_once('\n'))
        .context("expected exactly two newline-terminated lines in .ashnazg-owner")?;
    let unit = Unit::parse(unit).context("invalid unit in .ashnazg-owner")?;
    validate_label(label).context("invalid label in .ashnazg-owner")?;
    ensure!(label != "mig1", ".ashnazg-owner refers to the seed device");
    Ok((unit, label))
}

pub(super) fn reclaim(root: &Path, unit: &Unit) -> Result<()> {
    let p2 = root.join("p2");
    let run = p2.join("run");
    if !directory(&p2)? || !directory(&run)? {
        return Ok(());
    }
    let marker = run.join(MARKER);
    let Some(recorded) = read_regular(&marker)? else {
        return Ok(());
    };
    let (owner, label) = owner(&recorded)?;
    if owner.name() != unit.name() {
        return Ok(());
    }

    let a5 = root.join("a5");
    let lock_path = a5.join("darling-run.lock");
    ensure!(directory(&a5)?, "missing {}", a5.display());
    ensure!(
        metadata(&lock_path)?.is_some_and(|metadata| metadata.is_file()),
        "expected an existing regular lock file at {}",
        lock_path.display()
    );
    let lock =
        File::open(&lock_path).with_context(|| format!("cannot open {}", lock_path.display()))?;
    match lock.try_lock() {
        Ok(()) => {}
        Err(TryLockError::WouldBlock) => bail!(
            "another Darling session holds {}; wait for it to finish",
            lock_path.display()
        ),
        Err(error) => {
            return Err(error).with_context(|| format!("cannot lock {}", lock_path.display()));
        }
    }

    ensure!(
        directory(&p2)? && directory(&run)? && read_regular(&marker)?.as_deref() == Some(&recorded),
        ".ashnazg-owner changed while acquiring the Darling lock"
    );
    let descriptor = run.join("session.env");
    if let Some(contents) = read_regular(&descriptor)? {
        let mut labels = contents
            .split('\n')
            .filter_map(|line| line.strip_prefix("LABEL="));
        ensure!(
            labels.next() == Some(label) && labels.next().is_none(),
            "LABEL in {} does not match .ashnazg-owner",
            descriptor.display()
        );
    }

    let launch = a5.join("app-launch");
    let devices = launch.join("simdevice");
    ensure!(
        directory(&a5)? && directory(&launch)? && directory(&devices)?,
        "missing device directory {}",
        devices.display()
    );
    let clone = format!("s2-{label}");
    let clone_exists = directory(&devices.join(&clone))?;
    let mut shared = Vec::new();
    for name in SHARED_FILES {
        let path = run.join(name);
        if let Some(metadata) = metadata(&path)? {
            ensure!(
                !metadata.is_dir(),
                "unexpected directory at {}",
                path.display()
            );
            shared.push(name);
        }
    }

    // Each destination is a fresh private directory beside its source. Keep the
    // marker in place until every move succeeds so a retry can finish recovery.
    let quarantine = quarantine_dir(&run)?;
    if clone_exists {
        let clone_quarantine = quarantine_dir(&devices)?;
        move_to(&devices, &clone_quarantine, &clone)?;
    }
    for name in shared {
        move_to(&run, &quarantine, name)?;
    }
    move_to(&run, &quarantine, MARKER)
}

fn quarantine_dir(parent: &Path) -> Result<PathBuf> {
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    for attempt in 0..1024 {
        let path = parent.join(format!(
            ".ashnazg-quarantine-{}-{attempt}",
            std::process::id()
        ));
        match builder.create(&path) {
            Ok(()) => return Ok(path),
            Err(error) if error.kind() == ErrorKind::AlreadyExists => continue,
            Err(error) => {
                return Err(error).with_context(|| format!("cannot create {}", path.display()));
            }
        }
    }
    bail!(
        "cannot allocate a fresh quarantine directory in {}",
        parent.display()
    );
}

fn move_to(source: &Path, quarantine: &Path, name: &str) -> Result<()> {
    let from = source.join(name);
    let to = quarantine.join(name);
    fs::rename(&from, &to)
        .with_context(|| format!("cannot quarantine {} at {}", from.display(), to.display()))
}

#[cfg(test)]
mod tests {
    use super::*;

    const UNIT: &str = "ashnazg-linux-sim-0123456789abcdef0123456789abcdef.service";
    const OTHER_UNIT: &str = "ashnazg-linux-sim-ffffffffffffffffffffffffffffffff.service";

    struct Scratch {
        root: tempfile::TempDir,
        run: PathBuf,
        devices: PathBuf,
    }

    impl Scratch {
        fn new() -> Self {
            let root = tempfile::tempdir().unwrap();
            let run = root.path().join("p2/run");
            let devices = root.path().join("a5/app-launch/simdevice");
            fs::create_dir_all(&run).unwrap();
            fs::create_dir_all(devices.join("s2-live")).unwrap();
            fs::write(devices.join("s2-live/data"), "clone").unwrap();
            fs::write(root.path().join("a5/darling-run.lock"), "").unwrap();
            fs::write(run.join(MARKER), format!("{UNIT}\nlive\n")).unwrap();
            fs::write(run.join("session.env"), "LABEL=live\n").unwrap();
            fs::write(run.join("fb.shm"), "framebuffer").unwrap();
            Self { root, run, devices }
        }

        fn reclaim(&self) -> Result<()> {
            reclaim(self.root.path(), &Unit::parse(UNIT).unwrap())
        }

        fn assert_untouched(&self) {
            assert!(self.run.join(MARKER).exists());
            assert!(self.run.join("fb.shm").exists());
            assert!(self.devices.join("s2-live/data").exists());
        }
    }

    #[test]
    fn preserves_unmarked_and_other_units_scratch() {
        let scratch = Scratch::new();
        let marker = scratch.run.join(MARKER);
        fs::remove_file(&marker).unwrap();
        scratch.reclaim().unwrap();
        assert!(scratch.run.join("fb.shm").exists());

        fs::write(marker, format!("{OTHER_UNIT}\nelsewhere\n")).unwrap();
        scratch.reclaim().unwrap();
        scratch.assert_untouched();
    }

    #[test]
    fn refuses_unexpected_marker_and_descriptor() {
        let scratch = Scratch::new();
        for suffix in ["live", "live\nextra\n", "mig1\n", "\n", "../live\n"] {
            fs::write(scratch.run.join(MARKER), format!("{UNIT}\n{suffix}")).unwrap();
            assert!(scratch.reclaim().is_err(), "{suffix:?}");
            scratch.assert_untouched();
        }

        fs::write(scratch.run.join(MARKER), format!("{UNIT}\nlive\n")).unwrap();
        for descriptor in ["LABEL=other\n", "LABEL=live\nLABEL=live\n", "PREFIX=/tmp\n"] {
            fs::write(scratch.run.join("session.env"), descriptor).unwrap();
            assert!(scratch.reclaim().unwrap_err().to_string().contains("LABEL"));
            scratch.assert_untouched();
        }
    }

    #[test]
    fn cleanup_keeps_state_while_backend_lock_is_held() {
        let scratch = Scratch::new();
        let state = tempfile::tempdir().unwrap();
        for name in [super::super::SESSION_FILE, super::super::PID_FILE] {
            fs::write(state.path().join(name), "recorded").unwrap();
        }
        let lock = File::create(scratch.root.path().join("a5/darling-run.lock")).unwrap();
        lock.try_lock().unwrap();
        let result = super::super::clean_session(
            state.path(),
            scratch.root.path(),
            &Unit::parse(UNIT).unwrap(),
            || Ok(()),
        );
        assert!(format!("{:#}", result.unwrap_err()).contains("another Darling session holds"));
        scratch.assert_untouched();
        assert!(state.path().join(super::super::SESSION_FILE).exists());
        assert!(state.path().join(super::super::PID_FILE).exists());
    }

    #[test]
    fn refuses_to_create_a_missing_backend_lock() {
        let scratch = Scratch::new();
        let lock = scratch.root.path().join("a5/darling-run.lock");
        fs::remove_file(&lock).unwrap();
        assert!(
            scratch
                .reclaim()
                .unwrap_err()
                .to_string()
                .contains("existing regular lock")
        );
        scratch.assert_untouched();
        assert!(!lock.exists());
    }

    #[cfg(unix)]
    #[test]
    fn refuses_symlinked_intermediate_directory() {
        let scratch = Scratch::new();
        let outside = tempfile::tempdir().unwrap();
        let moved = outside.path().join("devices");
        fs::rename(&scratch.devices, &moved).unwrap();
        std::os::unix::fs::symlink(&moved, &scratch.devices).unwrap();
        assert!(
            scratch
                .reclaim()
                .unwrap_err()
                .to_string()
                .contains("symlink")
        );
        scratch.assert_untouched();
    }

    #[test]
    fn resumes_partial_recovery_and_moves_only_exact_owned_slots() {
        let scratch = Scratch::new();
        let previous = quarantine_dir(&scratch.run).unwrap();
        move_to(&scratch.run, &previous, "fb.shm").unwrap();
        for name in ["hid.pipe", "mDNSResponder", "session.env.tmp", "receipt"] {
            fs::write(scratch.run.join(name), name).unwrap();
        }
        for name in ["s2-live-other", "s2-mig1"] {
            fs::create_dir(scratch.devices.join(name)).unwrap();
        }

        scratch.reclaim().unwrap();
        scratch.reclaim().unwrap();
        assert_eq!(
            fs::read_to_string(previous.join("fb.shm")).unwrap(),
            "framebuffer"
        );
        let run_quarantine = fs::read_dir(&scratch.run)
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .find(|path| path.join(MARKER).is_file())
            .unwrap();
        assert_eq!(
            fs::read_to_string(run_quarantine.join(MARKER)).unwrap(),
            format!("{UNIT}\nlive\n")
        );
        for name in ["hid.pipe", "mDNSResponder", "session.env"] {
            assert!(run_quarantine.join(name).is_file());
            assert!(!scratch.run.join(name).exists());
        }
        assert!(!scratch.run.join(MARKER).exists());
        for name in ["session.env.tmp", "receipt"] {
            assert_eq!(fs::read_to_string(scratch.run.join(name)).unwrap(), name);
        }
        assert!(!scratch.devices.join("s2-live").exists());
        assert!(scratch.devices.join("s2-live-other").is_dir());
        assert!(scratch.devices.join("s2-mig1").is_dir());
        assert!(
            fs::read_dir(&scratch.devices)
                .unwrap()
                .any(|entry| { entry.unwrap().path().join("s2-live/data").is_file() })
        );
    }
}
