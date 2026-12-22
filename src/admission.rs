//! User-scoped capacity and resource admission. Durable reservations survive
//! worker death: an interrupted dispatch is never silently reassigned.
use std::{
    fs::{self, File, OpenOptions},
    io::{self, BufRead, Read, Write},
    os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
    path::{Component, Path, PathBuf},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

use crate::session::{
    Backend, ClientKind, DisposalEvidence, LeaseAuthority, Operation, SessionMode, SessionRequest,
    process_start_time,
};
use anyhow::{Context, Result, ensure};
use clap::Args;
use serde::{Deserialize, Serialize};

const GIB: u64 = 1 << 30;
// Envelope for the local test runner using *already booted* full Android guests.
const WORKER_COST: u64 = 2 * GIB;
const MAX_LEDGER: u64 = 4 * 1024 * 1024;

#[derive(Args)]
pub struct AdmissionArgs {
    /// Reserve resources until stdin sends ready and then released. Omit for a capacity report.
    #[arg(long)]
    hold: Option<String>,
    #[arg(long, default_value = "local")]
    project: String,
    #[arg(long)]
    resource: Vec<String>,
    #[arg(long)]
    interactive: bool,
    #[arg(long, default_value_t = 60, value_parser=clap::value_parser!(u64).range(1..=600))]
    timeout: u64,
    /// Reconcile one retained reservation after an independent teardown
    /// verifier has written a complete disposal receipt.
    #[arg(long, conflicts_with = "hold")]
    reconcile: Option<String>,
    /// Private JSON receipt proving complete disposal for --reconcile.
    #[arg(long = "disposal-proof", requires = "reconcile")]
    disposal_proof: Option<PathBuf>,
}

pub fn free_slots(
    requested: u64,
    cap: u64,
    held: u64,
    reserve: u64,
    headroom: u64,
    per_worker: u64,
    pressure: bool,
) -> u64 {
    if pressure || per_worker == 0 {
        return 0;
    }
    requested
        .min(cap.saturating_sub(held).saturating_sub(reserve))
        .min(headroom / per_worker)
}

#[derive(Clone, Copy, Serialize)]
struct Limit {
    cap: u64,
    reserve: u64,
    memory: u64,
    pressure: bool,
}

fn read_num(path: &Path) -> Option<u64> {
    fs::read_to_string(path).ok()?.trim().parse().ok()
}

fn constrain_memory(memory: &mut u64, ceiling: &str, current: u64) -> Option<()> {
    if ceiling.trim() != "max" {
        let ceiling = ceiling.trim().parse::<u64>().ok()?;
        *memory = (*memory).min(ceiling.saturating_sub(current));
    }
    Some(())
}

fn apply_memory_limits(memory: &mut u64, path: &Path, mount_root: bool) -> Option<()> {
    // The kernel's hierarchy root has no per-cgroup limit files. A delegated
    // mount may instead expose an ordinary, constrained cgroup as its root.
    let mut found = 0;
    for file in ["memory.max", "memory.high"] {
        let value = match fs::read_to_string(path.join(file)) {
            Ok(value) => value,
            Err(e) if mount_root && e.kind() == io::ErrorKind::NotFound => continue,
            Err(_) => return None,
        };
        found += 1;
        constrain_memory(memory, &value, read_num(&path.join("memory.current"))?)?;
    }
    // Missing just one file, or both limits with usage still visible, is
    // incomplete telemetry. Only the real root lacks all three.
    (found == 2 || (found == 0 && !path.join("memory.current").try_exists().ok()?)).then_some(())
}

fn cpu_bound(mut host: u64, mask: &str, quotas: &[String]) -> Option<u64> {
    // Cpus_allowed_list already intersects inherited cpusets and sched affinity.
    let mut count = 0u64;
    let mut previous = None;
    for range in mask.trim().split(',') {
        let (start, end) = range.split_once('-').unwrap_or((range, range));
        let start = start.parse::<u32>().ok()?;
        let end = end.parse::<u32>().ok()?;
        if previous.is_some_and(|last| last >= start) || end < start {
            return None;
        }
        count += u64::from(end - start) + 1;
        previous = Some(end);
    }
    host = host.min(count);
    for quota in quotas {
        let mut values = quota.split_whitespace();
        let limit = values.next()?;
        let period = values.next()?.parse::<u64>().ok()?;
        if period == 0 || values.next().is_some() {
            return None;
        }
        if limit != "max" {
            let limit = limit.parse::<u64>().ok()?;
            if limit == 0 {
                return None;
            }
            host = host.min((limit / period).max(1));
        }
    }
    Some(host)
}

fn linux_limits() -> Option<(u64, u64, bool)> {
    let text = fs::read_to_string("/proc/meminfo").ok()?;
    let mut memory = text
        .lines()
        .find_map(|line| line.strip_prefix("MemAvailable:"))?
        .split_whitespace()
        .next()?
        .parse::<u64>()
        .ok()?
        .checked_mul(1024)?;
    let cgroup = fs::read_to_string("/proc/self/cgroup").ok()?;
    let relative = Path::new(
        cgroup
            .lines()
            .find_map(|l| l.strip_prefix("0::/"))?
            .trim_start_matches('/'),
    );
    if relative
        .components()
        .any(|c| !matches!(c, Component::Normal(_)))
    {
        return None;
    }
    let mut pressure = false;
    let mut quotas = Vec::new();
    for dir in relative.ancestors() {
        let current = Path::new("/sys/fs/cgroup").join(dir);
        match fs::read_to_string(current.join("cpu.max")) {
            Ok(value) => quotas.push(value),
            // A controller may be enabled only at an ancestor.
            Err(e) if e.kind() == io::ErrorKind::NotFound => {}
            Err(_) => return None,
        }
        apply_memory_limits(&mut memory, &current, dir.as_os_str().is_empty())?;
        let psi = if dir.as_os_str().is_empty() {
            PathBuf::from("/proc/pressure/memory")
        } else {
            current.join("memory.pressure")
        };
        let text = fs::read_to_string(psi).ok()?;
        let full = text
            .lines()
            .find(|s| s.starts_with("full "))?
            .split_whitespace()
            .find_map(|x| x.strip_prefix("avg10="))?
            .parse::<f64>()
            .ok()?;
        pressure |= !full.is_finite() || !(0.0..1.0).contains(&full);
    }
    let status = fs::read_to_string("/proc/self/status").ok()?;
    let mask = status
        .lines()
        .find_map(|l| l.strip_prefix("Cpus_allowed_list:"))?;
    let cpus = std::thread::available_parallelism().map_or(1, usize::from) as u64;
    Some((
        cpu_bound(cpus, mask, &quotas)?,
        memory.saturating_sub(4 * GIB),
        pressure,
    ))
}

fn sample() -> Limit {
    let Some((cpus, memory, pressure)) = linux_limits() else {
        // External devices only. Unknown pressure must never expand parallelism.
        return Limit {
            cap: 1,
            reserve: 0,
            memory: WORKER_COST,
            pressure: false,
        };
    };
    // CPU limits total concurrency. Available memory was sampled *after*
    // resident workers consumed memory and only bounds additional work.
    let cap = (cpus / 2).clamp(1, 8);
    Limit {
        cap,
        reserve: interactive_reserve(
            cap,
            std::env::var_os("ASHNAZG_KEEP_INTERACTIVE").is_some(),
            std::env::var_os("CI").is_some(),
        ),
        memory,
        pressure,
    }
}

fn interactive_reserve(cap: u64, opted_in: bool, ci: bool) -> u64 {
    u64::from(cap >= 2 && opted_in && !ci)
}

#[derive(Clone, Serialize, Deserialize)]
struct Request {
    project: String,
    id: String,
    resources: Vec<String>,
    interactive: bool,
    booting: bool,
    expires: u64,
    #[serde(default)]
    holder_pid: u32,
    #[serde(default)]
    holder_start_time: u64,
    #[serde(default)]
    session_id: Option<String>,
    #[serde(default)]
    session_generation: Option<u64>,
    #[serde(default)]
    session_owner_id: Option<String>,
    #[serde(default)]
    quarantine_reason: Option<String>,
}

impl Request {
    fn new(project: &str, id: &str, resources: &[String], interactive: bool) -> Self {
        let mut resources = resources.to_vec();
        resources.sort_unstable();
        resources.dedup();
        Self {
            project: project.to_owned(),
            id: id.to_owned(),
            resources,
            interactive,
            booting: true,
            expires: 0,
            holder_pid: 0,
            holder_start_time: 0,
            session_id: None,
            session_generation: None,
            session_owner_id: None,
            quarantine_reason: None,
        }
    }
}

#[derive(Default, Serialize, Deserialize)]
#[serde(default)]
struct Ledger {
    // `last` is the rotating project cursor.  It is persisted with the
    // reservation ledger so separate invocations do not each start their own
    // fairness cycle after reading the same queue.
    last: String,
    held: Vec<Request>,
    queue: Vec<Request>,
    #[serde(default)]
    quarantined: Vec<Request>,
}

impl Ledger {
    fn reservations(&self) -> impl Iterator<Item = &Request> {
        self.held.iter().chain(&self.quarantined)
    }

    fn occupied(&self) -> u64 {
        self.held.len().saturating_add(self.quarantined.len()) as u64
    }

    fn available(&self, interactive: bool, limit: Limit) -> u64 {
        let held = self.occupied();
        // Held requests consume capacity while a boot in flight additionally
        // blocks only the next boot. Healthy work can continue on another
        // already-ready resource.
        let total = limit
            .cap
            .min(held.saturating_add(limit.memory / WORKER_COST));
        let reserve = if total < 2 || interactive || self.reservations().any(|r| r.interactive) {
            0
        } else {
            limit.reserve
        };
        free_slots(
            64,
            total,
            held,
            reserve,
            limit.memory,
            WORKER_COST,
            limit.pressure,
        )
    }

    fn can_start(&self, entry: &Request, limit: Limit) -> bool {
        // Only the initial high-memory phase is serialized.  A healthy
        // operation may be admitted while another request is still booting;
        // a second boot must wait for the first request's ready signal (or a
        // verified release).  Existing held requests are never preempted.
        (!entry.booting || !self.reservations().any(|r| r.booting))
            && self.available(entry.interactive, limit) > 0
            && !self
                .reservations()
                .any(|r| r.resources.iter().any(|k| entry.resources.contains(k)))
    }

    fn admit(&mut self, id: &str, limit: Limit) -> bool {
        // Select the next *project* in queue order after the persisted cursor,
        // then the first eligible request from that project.  This keeps FIFO
        // order within a project and gives a continuously replenished project
        // no way to starve another project's queued work.  Ineligible work is
        // skipped without advancing the cursor.
        let projects = self
            .queue
            .iter()
            .filter(|r| self.can_start(r, limit))
            .map(|r| r.project.as_str())
            .fold(Vec::<&str>::new(), |mut projects, project| {
                if !projects.contains(&project) {
                    projects.push(project);
                }
                projects
            });
        if projects.is_empty() {
            return false;
        }
        let start = self
            .last
            .is_empty()
            .then_some(0)
            .or_else(|| {
                projects
                    .iter()
                    .position(|project| *project == self.last)
                    .map(|i| (i + 1) % projects.len())
            })
            .unwrap_or(0);
        for offset in 0..projects.len() {
            let project = projects[(start + offset) % projects.len()];
            let Some((position, request)) =
                self.queue.iter().enumerate().find(|(_, request)| {
                    request.project == project && self.can_start(request, limit)
                })
            else {
                continue;
            };
            if request.id != id {
                return false;
            }
            self.last = request.project.clone();
            self.held.push(self.queue.remove(position));
            return true;
        }
        false
    }
}

fn state_root() -> Result<PathBuf> {
    let home = PathBuf::from(std::env::var_os("HOME").context("missing HOME")?);
    ensure!(home.is_absolute(), "HOME must be absolute");
    let root = home.join(".ashnazg-admission");
    if let Err(e) = fs::DirBuilder::new().mode(0o700).create(&root)
        && e.kind() != io::ErrorKind::AlreadyExists
    {
        return Err(e.into());
    }
    let meta = fs::symlink_metadata(&root)?;
    ensure!(
        meta.is_dir() && meta.uid() == fs::metadata(&home)?.uid() && meta.mode() & 0o077 == 0,
        "expected private admission root"
    );
    Ok(root)
}

fn transaction<T>(root: &Path, update: impl FnOnce(&mut Ledger) -> Result<T>) -> Result<T> {
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .mode(0o600)
        .open(root.join("lock"))?;
    ensure!(lock.metadata()?.is_file(), "invalid admission lock");
    lock.lock()?;
    let dest = root.join("ledger.json");
    let mut state = match OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(&dest)
    {
        Ok(file) => {
            let meta = file.metadata()?;
            ensure!(meta.is_file() && meta.len() <= MAX_LEDGER, "invalid ledger");
            serde_json::from_reader(file.take(MAX_LEDGER))?
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ledger::default(),
        Err(e) => return Err(e.into()),
    };
    let before = serde_json::to_vec(&state)?;
    let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
    // Waiting requests have no backend to dispose. Never evict a reservation
    // that has a session on the basis of process liveness.
    state.queue.retain(|r| {
        r.expires > now
            && !matches!(
                holder_status(r.holder_pid, r.holder_start_time),
                HolderStatus::Dead | HolderStatus::Reused
            )
    });
    // The session is recorded before its lease reaches the supervisor. Without
    // one, nothing was started, and no disposal proof could ever name it.
    state.held.retain(|r| {
        r.session_id.is_some()
            || !matches!(
                holder_status(r.holder_pid, r.holder_start_time),
                HolderStatus::Dead | HolderStatus::Reused
            )
    });
    let result = update(&mut state)?;
    let bytes = serde_json::to_vec(&state)?;
    if before == bytes {
        return Ok(result);
    }
    ensure!(bytes.len() as u64 <= MAX_LEDGER, "admission ledger full");
    let tmp = root.join(format!("stage-{}", std::process::id()));
    // The ledger lock is held, so a file with this PID is an interrupted write.
    if let Err(error) = fs::remove_file(&tmp) {
        ensure!(error.kind() == io::ErrorKind::NotFound, error);
    }
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&tmp)?;
    file.write_all(&bytes)?;
    file.sync_all()?;
    fs::rename(tmp, dest)?;
    File::open(root)?.sync_all()?;
    Ok(result)
}

fn valid_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 128
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum HolderStatus {
    Alive,
    Dead,
    Reused,
    Unknown,
}

fn holder_status(pid: u32, start_time: u64) -> HolderStatus {
    if pid == 0 || start_time == 0 {
        return HolderStatus::Unknown;
    }
    #[cfg(target_os = "linux")]
    {
        match process_start_time(pid) {
            Some(current) if current == start_time => HolderStatus::Alive,
            Some(_) => HolderStatus::Reused,
            None => match fs::symlink_metadata(format!("/proc/{pid}/stat")) {
                Ok(_) => HolderStatus::Unknown,
                Err(error) if error.kind() == io::ErrorKind::NotFound => HolderStatus::Dead,
                Err(_) => HolderStatus::Unknown,
            },
        }
    }
    #[cfg(target_os = "macos")]
    {
        match process_start_time(pid) {
            Some(current) if current == start_time => HolderStatus::Alive,
            Some(_) => HolderStatus::Reused,
            None => {
                let result = unsafe { libc::kill(pid as libc::pid_t, 0) };
                if result != 0 && io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH) {
                    HolderStatus::Dead
                } else {
                    HolderStatus::Unknown
                }
            }
        }
    }
    #[cfg(all(not(target_os = "linux"), not(target_os = "macos")))]
    {
        HolderStatus::Unknown
    }
}

fn private_disposal_evidence(path: &Path) -> Result<DisposalEvidence> {
    let proof = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .context("cannot open disposal proof")?;
    let metadata = proof.metadata()?;
    ensure!(
        metadata.file_type().is_file() && !metadata.file_type().is_symlink(),
        "disposal proof must be a regular file"
    );
    #[cfg(unix)]
    {
        ensure!(
            metadata.uid() == unsafe { libc::geteuid() },
            "disposal proof must be owned by the current user"
        );
        ensure!(
            metadata.mode() & 0o7777 == 0o600,
            "disposal proof must have mode 0600"
        );
    }
    ensure!(metadata.len() <= 64 * 1024, "disposal proof is too large");
    let mut bytes = Vec::new();
    proof.take(64 * 1024 + 1).read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() as u64 == metadata.len(),
        "disposal proof changed while reading"
    );
    Ok(serde_json::from_slice(&bytes)?)
}

fn same_reservation(left: &Request, right: &Request) -> bool {
    left.project == right.project
        && left.id == right.id
        && left.resources == right.resources
        && left.interactive == right.interactive
        && left.booting == right.booting
        && left.holder_pid == right.holder_pid
        && left.holder_start_time == right.holder_start_time
        && left.session_id == right.session_id
        && left.session_generation == right.session_generation
        && left.session_owner_id == right.session_owner_id
}

fn quarantine(root: &Path, expected: &Request, reason: &str) -> Result<()> {
    transaction(root, |ledger| {
        let Some(position) = ledger
            .held
            .iter()
            .position(|request| same_reservation(request, expected))
        else {
            ensure!(
                ledger
                    .quarantined
                    .iter()
                    .any(|request| same_reservation(request, expected)),
                "reservation changed during quarantine"
            );
            return Ok(());
        };
        let mut request = ledger.held.remove(position);
        request.quarantine_reason = Some(reason.chars().take(256).collect());
        ledger.quarantined.push(request);
        Ok(())
    })
}

fn reconcile(root: &Path, id: &str, proof_path: &Path) -> Result<()> {
    ensure!(valid_id(id), "invalid reservation id");
    let request = transaction(root, |ledger| {
        ledger
            .held
            .iter()
            .chain(ledger.quarantined.iter())
            .find(|request| request.id == id)
            .cloned()
            .context("reservation is not retained in the held or quarantined ledger")
    })?;
    let status = holder_status(request.holder_pid, request.holder_start_time);
    if status == HolderStatus::Alive {
        anyhow::bail!("owner process is still alive; reservation remains held");
    }
    let evidence = match private_disposal_evidence(proof_path) {
        Ok(evidence) => evidence,
        Err(error) => {
            quarantine(root, &request, &format!("invalid disposal proof: {error}"))?;
            anyhow::bail!("reservation quarantined: invalid disposal proof")
        }
    };
    let matches_request = request.session_id.as_deref() == Some(evidence.session_id.as_str())
        && request.session_generation == Some(evidence.generation)
        && request.session_owner_id.as_deref() == Some(evidence.owner_id.as_str())
        && request.holder_pid == evidence.owner_pid
        && request.holder_start_time == evidence.owner_start_time
        && evidence.reservation_id == id;
    if !matches_request {
        quarantine(
            root,
            &request,
            "disposal evidence does not match retained reservation",
        )?;
        anyhow::bail!("reservation quarantined: disposal evidence mismatch")
    }
    if status != HolderStatus::Dead {
        quarantine(
            root,
            &request,
            "holder process identity is reused or unavailable",
        )?;
        anyhow::bail!("reservation quarantined: holder process identity is not proven dead")
    }
    let authority = LeaseAuthority::from_user_state()?;
    if let Err(error) = authority.reconcile_abandoned(&evidence) {
        quarantine(
            root,
            &request,
            &format!("session reconciliation refused: {error}"),
        )?;
        anyhow::bail!("reservation quarantined: session reconciliation refused")
    }
    transaction(root, |ledger| {
        let position = ledger.held.iter().position(|candidate| {
            same_reservation(candidate, &request)
                && candidate.session_generation == Some(evidence.generation)
        });
        if let Some(position) = position {
            ledger.held.remove(position);
            return Ok(());
        }
        let position = ledger.quarantined.iter().position(|candidate| {
            same_reservation(candidate, &request)
                && candidate.session_generation == Some(evidence.generation)
        });
        if let Some(position) = position {
            ledger.quarantined.remove(position);
            return Ok(());
        }
        anyhow::bail!("retained reservation changed during reconciliation")
    })?;
    println!(
        "{}",
        serde_json::json!({
            "reconciled": true,
            "reservation_id": id,
            "session_id": evidence.session_id,
            "generation": evidence.generation,
            "quarantined": false,
        })
    );
    Ok(())
}

fn grant_reader_connected() -> bool {
    // The capacity subprocess is in a separate process group. Its supervisor
    // can disappear while it waits for memory or another boot to finish.
    // Poll the reply pipe without consuming any commands on stdin.
    let mut stdout = libc::pollfd {
        fd: libc::STDOUT_FILENO,
        events: 0,
        revents: 0,
    };
    loop {
        // SAFETY: stdout is one initialized descriptor, valid throughout poll.
        if unsafe { libc::poll(&mut stdout, 1, 0) } >= 0 {
            return stdout.revents & (libc::POLLERR | libc::POLLHUP | libc::POLLNVAL) == 0;
        }
        if io::Error::last_os_error().kind() != io::ErrorKind::Interrupted {
            return false;
        }
    }
}

pub fn run(args: AdmissionArgs) -> Result<()> {
    let root = state_root()?;
    if let Some(id) = args.reconcile {
        let proof = args
            .disposal_proof
            .context("--disposal-proof is required with --reconcile")?;
        return reconcile(&root, &id, &proof);
    }
    let Some(id) = args.hold else {
        let limit = sample();
        let summary = transaction(&root, |s| {
            Ok(serde_json::json!({
                "limit":limit, "held":s.held.len(),"queued":s.queue.len(),
                "quarantined":s.quarantined.len(),
                "available":s.available(args.interactive,limit)
            }))
        })?;
        println!("{summary}");
        return Ok(());
    };
    ensure!(
        valid_id(&id)
            && valid_id(&args.project)
            && args.resource.len() <= 65
            && args.resource.iter().all(|v| valid_id(v)),
        "invalid request"
    );
    let mut request = Request::new(&args.project, &id, &args.resource, args.interactive);
    request.holder_pid = std::process::id();
    request.holder_start_time = process_start_time(request.holder_pid).unwrap_or(0);
    let started = Instant::now();
    transaction(&root, |s| {
        ensure!(
            s.queue.len() < 256 && !s.reservations().chain(&s.queue).any(|r| r.id == id),
            "reservation unavailable"
        );
        request.expires =
            SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs() + args.timeout + 2;
        s.queue.push(request);
        Ok(())
    })?;
    let mut healthy = 0;
    loop {
        if started.elapsed() >= Duration::from_secs(args.timeout) {
            transaction(&root, |s| {
                s.queue.retain(|r| r.id != id);
                Ok(())
            })?;
            anyhow::bail!("capacity unavailable");
        }
        let mut limit = sample();
        if limit.pressure || limit.memory < WORKER_COST {
            healthy = 0;
        } else {
            healthy += 1;
        }
        if healthy < 3 {
            limit.cap = limit.cap.min(1);
        }
        let decision = transaction(&root, |s| {
            if !grant_reader_connected() {
                s.queue.retain(|r| r.id != id);
                return Ok(None);
            }
            Ok(Some(s.admit(&id, limit)))
        })?;
        match decision {
            None => anyhow::bail!("capacity grant reader disconnected"),
            Some(true) => break,
            Some(false) => std::thread::sleep(Duration::from_millis(150)),
        }
    }
    let result = serve_slot(&root, &id);
    // `serve_slot` removes the lease only when session acquisition fails.  If
    // startup or teardown is otherwise unconfirmed, the held request remains
    // booting and therefore keeps the single boot permit until recovery has
    // verified disposal.  A ready signal has already released that permit.
    result
}

fn serve_slot(root: &Path, id: &str) -> Result<()> {
    let opened = LeaseAuthority::from_user_state().and_then(|authority| {
        let lease = authority.acquire(SessionRequest {
            worktree: std::env::current_dir()?,
            owner_id: id.to_string(),
            backend: Backend::Adb,
            mode: SessionMode::Relaunch,
            client_kind: ClientKind::Test,
            ttl_seconds: 1200,
        })?;
        Ok((authority, lease))
    });
    let (authority, lease) = match opened {
        Ok(owned) => owned,
        Err(e) => {
            transaction(root, |s| {
                s.held.retain(|r| r.id != id);
                Ok(())
            })?;
            return Err(e);
        }
    };
    transaction(root, |ledger| {
        let slot = ledger
            .held
            .iter_mut()
            .find(|request| request.id == id)
            .context("missing reservation")?;
        slot.session_id = Some(lease.fence.session_id.clone());
        slot.session_generation = Some(lease.fence.generation);
        slot.session_owner_id = Some(lease.fence.owner_id.clone());
        Ok(())
    })?;
    authority.mark_attached(&lease.fence)?;
    // Keep this admitted backend operation pinned until the owning pipe reports
    // disposal. Each new mutation must also pass a fresh active-state check.
    let permit = authority.begin_operation(&lease.fence, Operation::Start)?;
    println!("{}", serde_json::to_string(&lease)?);
    io::stdout().flush()?;
    // On EOF / malformed messages retain the reservation for reconciliation.
    for line in io::stdin().lock().take(1024 * 1024).lines() {
        let line = line?;
        // Expiry does not take the guest away from its holder: this lease still
        // names it, and only a recovered generation forbids disposing of it.
        if line == "teardown" {
            let ok = authority.assert_teardown(&lease.fence).is_ok();
            println!("{}", serde_json::json!({"ok":ok}));
            io::stdout().flush()?;
            continue;
        }
        // Refuse new work on an expired or draining lease, but keep serving:
        // the supervisor still has to dispose of the guest and report it here.
        if !matches!(line.as_str(), "released" | "released-json")
            && (permit.check().is_err()
                || authority
                    .assert_current(&lease.fence, Operation::Input)
                    .is_err())
        {
            println!("{}", serde_json::json!({"ok":false}));
            io::stdout().flush()?;
            continue;
        }
        match line.as_str() {
            "check" => {}
            value if value.starts_with("bind-fixture ") || value.starts_with("check-fixture ") => {
                // This worker protocol supports only the dedicated fixture.
                // A refused identity must still let its supervisor dispose
                // of the guest and report verified cleanup on this pipe.
                const FIXTURE: &str = "dev.ashnazg.fixture";
                let (op, digest) = value.split_once(' ').context("missing digest")?;
                let observed = if op == "bind-fixture" {
                    authority.bind_bundle_identity(&lease.fence, FIXTURE, digest)
                } else {
                    authority.assert_bundle_identity(&lease.fence, FIXTURE, FIXTURE)
                };
                if !observed.is_ok_and(|handle| {
                    handle
                        .app_identity
                        .is_some_and(|app| app.bundle_id == FIXTURE && app.digest == digest)
                }) {
                    println!("{}", serde_json::json!({"ok":false}));
                    io::stdout().flush()?;
                    continue;
                }
            }
            value if value.starts_with("bound ") => {
                let port: u16 = value[6..].parse()?;
                authority.publish_endpoints(
                    &lease.fence,
                    vec![crate::session::BoundEndpoint {
                        name: "agent".to_string(),
                        address: format!("127.0.0.1:{port}"),
                    }],
                )?;
            }
            "ready" => {
                transaction(root, |s| {
                    let slot = s
                        .held
                        .iter_mut()
                        .find(|r| r.id == id)
                        .context("missing reservation")?;
                    ensure!(slot.booting, "already ready");
                    slot.booting = false;
                    Ok(())
                })?;
            }
            "released" | "released-json" => {
                drop(permit);
                authority.drain(&lease.fence)?;
                authority.confirm_drained(&lease.fence)?;
                let released = authority.release(&lease.fence)?;
                transaction(root, |s| {
                    s.held.retain(|r| r.id != id);
                    Ok(())
                })?;
                if line == "released-json" {
                    println!("{}", serde_json::to_string(&released)?);
                    io::stdout().flush()?;
                }
                return Ok(());
            }
            _ => anyhow::bail!("invalid reservation state"),
        }
        println!("{}", serde_json::json!({"ok":true}));
        io::stdout().flush()?;
    }
    anyhow::bail!("reservation quarantined pending verified cleanup")
}

pub fn estimate() -> u64 {
    let limit = sample();
    Ledger::default().available(false, limit)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn disposal_receipt_is_bounded_and_must_be_private_and_direct() {
        use std::os::unix::fs::{PermissionsExt, symlink};
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("disposal");
        let link = dir.path().join("link");
        let mut file = OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(&path)
            .unwrap();
        let evidence = serde_json::json!({
            "schema":1,"reservation_id":"worker","session_id":"one","generation":1,
            "owner_id":"old","owner_pid":101,"owner_start_time":42,"verified_by":"supervisor",
            "backend_disposed":true,"endpoints_closed":true,"credentials_reset":true,
            "process_group_empty":true
        });
        serde_json::to_writer(&file, &evidence).unwrap();
        assert_eq!(private_disposal_evidence(&path).unwrap().owner_pid, 101);
        symlink(&path, &link).unwrap();
        assert!(private_disposal_evidence(&link).is_err());
        file.set_permissions(fs::Permissions::from_mode(0o644))
            .unwrap();
        assert!(private_disposal_evidence(&path).is_err());
        file.set_permissions(fs::Permissions::from_mode(0o600))
            .unwrap();
        file.write_all(&vec![b' '; 65536]).unwrap();
        assert!(private_disposal_evidence(&path).is_err());
    }

    #[test]
    fn a_dead_holder_without_a_session_frees_its_slot_after_an_interrupted_write() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().to_owned();
        let mut dead = std::process::Command::new("sleep")
            .arg("30")
            .spawn()
            .unwrap();
        let holder = (dead.id(), process_start_time(dead.id()).unwrap());
        let request = |id: &str, session: Option<&str>| {
            let mut request = Request::new("p", id, &[], false);
            (request.holder_pid, request.holder_start_time) = holder;
            request.session_id = session.map(str::to_owned);
            request
        };
        transaction(&root, |ledger| {
            ledger.held.push(request("no-session", None));
            ledger.held.push(request("with-session", Some("one")));
            Ok(())
        })
        .unwrap();
        let held = |root: &Path| {
            transaction(root, |ledger| {
                Ok(ledger.held.iter().map(|r| r.id.clone()).collect::<Vec<_>>())
            })
            .unwrap()
        };
        assert_eq!(held(&root), ["no-session", "with-session"]);
        dead.kill().unwrap();
        dead.wait().unwrap();
        // A write interrupted earlier under this PID must not block this one.
        fs::write(root.join(format!("stage-{}", std::process::id())), "x").unwrap();
        assert_eq!(held(&root), ["with-session"]);
    }

    #[test]
    fn scope_memory_uses_the_smallest_root_or_child_ceiling() {
        let mut memory = 12 * GIB;
        constrain_memory(&mut memory, "max", 0).unwrap();
        assert!(constrain_memory(&mut memory, "10 GiB", 0).is_none());
        assert_eq!(memory, 12 * GIB);
        constrain_memory(&mut memory, &(10 * GIB).to_string(), 3 * GIB).unwrap();
        assert_eq!(memory, 7 * GIB);
        constrain_memory(&mut memory, &(9 * GIB).to_string(), GIB).unwrap();
        assert_eq!(memory, 7 * GIB);
        assert!(constrain_memory(&mut memory, "malformed", 0).is_none());
    }

    #[test]
    fn only_the_kernel_root_can_lack_the_memory_controller_files() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path();
        let mut memory = 120;
        assert_eq!(apply_memory_limits(&mut memory, path, true), Some(()));
        assert_eq!(memory, 120);
        assert_eq!(apply_memory_limits(&mut memory, path, false), None);
        fs::write(path.join("memory.current"), "40").unwrap();
        assert_eq!(apply_memory_limits(&mut memory, path, true), None);
        fs::write(path.join("memory.high"), "100").unwrap();
        assert_eq!(apply_memory_limits(&mut memory, path, true), None);
        fs::write(path.join("memory.max"), "90").unwrap();
        assert_eq!(apply_memory_limits(&mut memory, path, true), Some(()));
        assert_eq!(memory, 50);
    }

    #[test]
    fn resident_workers_are_not_subtracted_twice_from_incremental_headroom() {
        let mut ledger = Ledger::default();
        let mut policy = Limit {
            cap: 4,
            reserve: 1,
            memory: WORKER_COST,
            pressure: false,
        };
        assert_eq!(ledger.available(false, policy), 1); // one-slot host
        let mut resident = Request::new("p", "id", &[], false);
        resident.booting = false;
        ledger.held.push(resident);
        assert_eq!(ledger.available(false, policy), 0); // interactive reserve
        assert_eq!(ledger.available(true, policy), 1);
        policy.reserve = 0;
        assert_eq!(ledger.available(false, policy), 1);
        policy.memory -= 1;
        assert_eq!(ledger.available(false, policy), 0);
        policy.memory = WORKER_COST * 7;
        assert_eq!(ledger.available(false, policy), 3); // cpu cap
        policy.pressure = true;
        assert_eq!(ledger.available(true, policy), 0);
    }

    #[test]
    fn intersect_effective_cpu_mask_with_all_ancestor_limits() {
        let quotas = [
            "max 100000".into(),
            "350000 100000".into(),
            "800000 100000".into(),
        ];
        assert_eq!(cpu_bound(16, "0-3,6,8-11", &quotas), Some(3));
        assert_eq!(cpu_bound(16, "2,9", &quotas), Some(2));
        assert_eq!(cpu_bound(16, "0-15", &["30000 100000".into()]), Some(1));
        for mask in ["", "0-1,1", "9-0", "0-9,"] {
            assert_eq!(cpu_bound(16, mask, &quotas), None);
        }
        for quota in ["0 1000", "10000 0", "max", "max 1 1"] {
            assert_eq!(cpu_bound(16, "0-15", &[quota.into()]), None);
        }
    }

    #[test]
    fn protect_reserve_and_unknown_costs() {
        assert_eq!(free_slots(6, 4, 2, 1, 6, 2, false), 1);
        assert_eq!(free_slots(6, 4, 2, 0, 6, 2, false), 2);
        assert_eq!(free_slots(6, 4, 4, 1, 6, 2, false), 0);
        assert_eq!(free_slots(6, 4, 1, 0, 6, 2, true), 0);
        assert_eq!(free_slots(6, 4, 1, 0, 6, 0, false), 0);
    }

    #[test]
    fn interactive_reserve_is_development_only() {
        assert_eq!(interactive_reserve(1, true, false), 0);
        assert_eq!(interactive_reserve(2, false, false), 0);
        assert_eq!(interactive_reserve(2, true, true), 0);
        assert_eq!(interactive_reserve(2, true, false), 1);
    }

    #[test]
    fn stagger_then_serialize_exclusive_accounts() {
        let mut ledger = Ledger::default();
        let policy = Limit {
            cap: 3,
            reserve: 1,
            memory: 8 * GIB,
            pressure: false,
        };
        let mut first = Request::new("a", "a1", &["shared".into()], false);
        let second = Request::new("b", "b1", &["shared".into()], false);
        let third = Request::new("a", "a2", &[], false);
        let fourth = Request::new("b", "b2", &[], true);
        ledger.held.push(first.clone());
        assert!(!ledger.can_start(&third, policy));
        first.booting = false;
        ledger.held[0] = first;
        assert!(!ledger.can_start(&second, policy));
        assert!(ledger.can_start(&third, policy));
        ledger.held.push(Request {
            booting: false,
            ..third
        });
        assert!(ledger.can_start(&fourth, policy));
        assert!(!ledger.can_start(
            &Request {
                interactive: false,
                ..fourth
            },
            policy
        ));
    }

    #[test]
    fn healthy_work_can_continue_during_a_single_boot() {
        let mut ledger = Ledger::default();
        let policy = Limit {
            cap: 3,
            reserve: 0,
            memory: 8 * GIB,
            pressure: false,
        };
        let boot = Request::new("boot", "boot-1", &[], false);
        ledger.held.push(boot);
        let healthy = Request {
            booting: false,
            ..Request::new("healthy", "healthy-1", &[], false)
        };
        let second_boot = Request::new("other", "other-1", &[], false);
        assert!(ledger.can_start(&healthy, policy));
        assert!(!ledger.can_start(&second_boot, policy));
    }

    #[test]
    fn interactive_request_may_consume_the_reserved_slot() {
        let mut ledger = Ledger::default();
        let policy = Limit {
            cap: 4,
            reserve: 1,
            memory: WORKER_COST * 7,
            pressure: false,
        };
        let resident = Request {
            booting: false,
            ..Request::new("ci", "ci-1", &[], false)
        };
        ledger.held.push(resident);
        assert_eq!(ledger.available(false, policy), 2);
        assert_eq!(ledger.available(true, policy), 3);
    }

    #[test]
    fn rotating_cursor_gives_each_project_bounded_progress() {
        let mut ledger = Ledger::default();
        let policy = Limit {
            cap: 4,
            reserve: 0,
            memory: 16 * GIB,
            pressure: false,
        };
        for (project, id) in [("a", "a1"), ("a", "a2"), ("b", "b1"), ("b", "b2")] {
            ledger.queue.push(Request::new(project, id, &[], false));
        }
        assert!(ledger.admit("a1", policy));
        ledger.held[0].booting = false;
        assert!(ledger.admit("b1", policy));
        ledger.held[1].booting = false;
        assert!(ledger.admit("a2", policy));
        ledger.held[2].booting = false;
        assert!(ledger.admit("b2", policy));
        assert_eq!(
            ledger
                .held
                .iter()
                .map(|request| request.id.as_str())
                .collect::<Vec<_>>(),
            ["a1", "b1", "a2", "b2"]
        );
    }
}
