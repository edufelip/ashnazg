use std::{path::PathBuf, time::Duration};

use anyhow::{Context, bail};
use clap::{CommandFactory, FromArgMatches, Parser, Subcommand};
use futures_util::FutureExt;
use serde_json::Value;
use tokio_util::sync::CancellationToken;

mod linux_sim;
mod microvm;
mod route;
mod suite;
mod workflow;
mod x86sim;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum McpBackend {
    External,
    Native,
}

fn select_mcp_backend(token_present: bool, os: &str, arch: &str) -> anyhow::Result<McpBackend> {
    if token_present {
        return Ok(McpBackend::External);
    }
    if os == "macos" && arch == "aarch64" {
        return Ok(McpBackend::Native);
    }
    bail!("MCP requires ASHNAZG_TOKEN for external Android; native startup requires macOS/aarch64")
}

#[derive(Parser)]
#[command(
    name = "ashnazg",
    version,
    about = "Host control CLI and MCP server for Ashnazg Android agent"
)]
struct Cli {
    #[command(subcommand)]
    command: Option<CommandLine>,
}

#[derive(Subcommand)]
enum CommandLine {
    /// Show which commands this binary compiles, supports on this host, and has qualified.
    Capabilities {
        /// Emit machine-readable schema-1 JSON inventory.
        #[arg(long)]
        json: bool,
        /// Query availability of one command path (for example: "mcp" or "session start").
        #[arg(long)]
        query: Option<String>,
        /// Optional package manifest.json bound to this binary's runtime_source_sha.
        #[arg(long, value_name = "PATH")]
        manifest: Option<PathBuf>,
        /// Optional local JSON file containing qualifying receipt records (read-only).
        #[arg(long, value_name = "PATH")]
        receipts: Option<PathBuf>,
    },
    /// Start, inspect, renew or drain an isolated lease.
    Session(ashnazg::session::SessionArgs),
    /// Manage a local pool with a verified ReDroid session.
    Pool(ashnazg::pool::PoolArgs),
    /// Explain or execute a pinned Android fixture request.
    Run(route::RunArgs),
    /// Inspect a local APK without running Android or installing the app.
    ApkDoctor {
        apk: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// Report available test slots or reserve a set of exclusive resources.
    Capacity(ashnazg::admission::AdmissionArgs),
    /// Plan or execute a directory of mobile test flows.
    Test(suite::TestArgs),
    /// Run developer, fleet, routing, debugging and benchmark workflows.
    #[command(disable_help_flag = true)]
    Workflow {
        #[arg(trailing_var_arg = true, allow_hyphen_values = true)]
        args: Vec<String>,
    },
    /// Capture one bounded live exploration observation or perform one tap.
    ExploreStep(ashnazg::explore::ExploreStepArgs),
    /// Verify an existing suite against its original run ID and manifest digest.
    Verify(suite::VerifyArgs),
    /// Run the MCP server. Defaults to stdio; --http starts authenticated Streamable HTTP.
    Mcp {
        #[arg(long, value_name = "LOOPBACK:PORT")]
        http: Option<String>,
        /// Opt in to extended UI controls on a compatible external Android guest.
        #[arg(long, conflicts_with_all=["http","ios_fixture","ios_app"])]
        ui_extensions: bool,
        /// Verify a supervisor-defined goal on a leased external Android session.
        #[arg(long, conflicts_with_all=["http","ios_fixture","ios_app","ui_extensions"])]
        goal_dir: Option<PathBuf>,
        /// Serve stdio MCP for the live iOS fixture session (macOS only).
        #[arg(long)]
        ios_fixture: bool,
        /// Serve stdio MCP for an external iOS app session pinned by this manifest (macOS only).
        #[arg(long, value_name = "MANIFEST")]
        ios_app: Option<PathBuf>,
        /// Attach generic Android MCP to an already-owned session lease.
        #[command(flatten)]
        mcp_lease: ashnazg::session::McpLeaseArgs,
        #[cfg(target_os = "linux")]
        #[command(flatten)]
        linux_ios: ashnazg::linux_ios_mcp::LinuxIosMcpArgs,
    },
    /// Perform one guest JSON-RPC call.
    Rpc {
        method: String,
        #[arg(default_value = "{}")]
        params: String,
    },
    /// Install an APK through adb on the explicit ANDROID_SERIAL device.
    Install {
        apk: PathBuf,
        #[arg(long)]
        launch: Option<String>,
    },
    /// Start the native macOS Apple Silicon Linux VM and loopback ADB relay.
    Up(microvm::UpArgs),
    /// Control the Linux/x86_64 iOS Simulator backend.
    LinuxSim(linux_sim::LinuxSimArgs),
    /// Run the Linux/x86_64 x86sim trial harness (see `ashnazg x86sim --help`).
    X86sim(x86sim::X86simArgs),
}

fn collect_command_paths(cmd: &clap::Command, prefix: &str, out: &mut Vec<String>) {
    for sub in cmd.get_subcommands() {
        let name = sub.get_name();
        if name == "help" || sub.is_hide_set() {
            continue;
        }
        let path = if prefix.is_empty() {
            name.to_string()
        } else {
            format!("{prefix} {name}")
        };
        out.push(path.clone());
        collect_command_paths(sub, &path, out);
    }
}

fn parse_cli() -> anyhow::Result<(Cli, Vec<String>)> {
    let base = Cli::command();
    let mut paths = Vec::new();
    collect_command_paths(&base, "", &mut paths);
    let summary = ashnazg::capability_help::evaluate_local_defaults(&paths)?;
    let long_help = ashnazg::capability_help::format_long_help(&summary);
    let matches = base.after_long_help(long_help).get_matches();
    let cli = Cli::from_arg_matches(&matches)?;
    Ok((cli, paths))
}

fn run_capabilities(
    json: bool,
    query: Option<String>,
    manifest_path: Option<PathBuf>,
    receipts_path: Option<PathBuf>,
    command_paths: &[String],
) -> anyhow::Result<()> {
    let mut binary = ashnazg::capability_help::BinaryIdentity::current();
    if let Some(path) = manifest_path {
        let loaded = ashnazg::capability_help::load_manifest_file(
            &path,
            binary.runtime_source_sha.as_deref(),
        )?;
        binary.release = loaded.release;
        binary.manifest_sha256 = Some(loaded.manifest_sha256);
    }
    let receipts = match receipts_path {
        Some(path) => ashnazg::capability_help::load_receipts_file(&path)?,
        None => Vec::new(),
    };
    let request = ashnazg::capability_help::CapabilityRequest {
        binary,
        host: ashnazg::capability_help::HostPlatform::current(),
        commands: command_paths.to_vec(),
        receipts,
        query,
    };
    let report = ashnazg::capability_help::evaluate(&request)?;
    if json {
        println!("{}", serde_json::to_string_pretty(&report)?);
    } else {
        println!("{}", ashnazg::capability_help::format_long_help(&report));
    }
    Ok(())
}

fn main() -> anyhow::Result<()> {
    #[cfg(unix)]
    match ashnazg::stdio_bridge::hidden_child_fd(std::env::args_os()) {
        Ok(Some(fd)) => {
            if ashnazg::stdio_bridge::run_hidden_child(fd).is_err() {
                std::process::exit(1);
            }
            return Ok(());
        }
        Err(_) => std::process::exit(1),
        Ok(None) => {}
    }
    let (cli, command_paths) = parse_cli()?;
    if let Some(CommandLine::Capabilities {
        json,
        query,
        manifest,
        receipts,
    }) = cli.command
    {
        return run_capabilities(json, query, manifest, receipts, &command_paths);
    }
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?
        .block_on(run(cli))
}

async fn run(cli: Cli) -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("warn")),
        )
        .with_writer(std::io::stderr)
        .init();
    match cli.command {
        None => serve_mcp(None, false, None).await,
        Some(CommandLine::Capabilities { .. }) => unreachable!("handled before runtime startup"),
        Some(CommandLine::Pool(args)) => ashnazg::pool::run(args),
        Some(CommandLine::Session(args)) => ashnazg::session::run(args),
        Some(CommandLine::Run(args)) => route::run(args),
        Some(CommandLine::Capacity(args)) => ashnazg::admission::run(args),
        Some(CommandLine::Test(args)) => suite::run(args),
        Some(CommandLine::Workflow { args }) => workflow::run(args),
        Some(CommandLine::ExploreStep(args)) => ashnazg::explore::run(args).await,
        Some(CommandLine::Verify(args)) => suite::verify(args),
        Some(CommandLine::ApkDoctor { apk, json }) => {
            let Ok(report) = ashnazg::apk_doctor::diagnose(&apk) else {
                eprintln!("APK cannot be inspected safely");
                std::process::exit(2);
            };
            if json {
                println!("{}", serde_json::to_string(&report)?);
            } else {
                println!("{}", serde_json::to_string_pretty(&report)?);
            }
            Ok(())
        }
        Some(CommandLine::Mcp {
            http,
            ios_fixture,
            ios_app,
            ui_extensions,
            goal_dir,
            mcp_lease,
            #[cfg(target_os = "linux")]
            linux_ios,
        }) => {
            #[cfg(target_os = "linux")]
            if linux_ios.is_requested() {
                if http.is_some()
                    || ios_fixture
                    || ios_app.is_some()
                    || goal_dir.is_some()
                    || ui_extensions
                    || mcp_lease.is_requested()
                {
                    bail!(
                        "--linux-ios-root is stdio-only and cannot be combined with another MCP provider"
                    );
                }
                return ashnazg::linux_ios_mcp::run(linux_ios).await;
            }
            if let Some(directory) = goal_dir {
                let attachment = mcp_lease
                    .attach()?
                    .context("--goal-dir requires an attached Android lease")?;
                let lease =
                    ashnazg::mcp::LeaseContext::new(attachment.authority, attachment.handle.fence)?;
                ashnazg::mcp::serve_stdio_with_goal(
                    ashnazg::HostConfig::from_env()?,
                    lease,
                    &directory,
                )
                .await
            } else if ui_extensions {
                if mcp_lease.is_requested() {
                    bail!("lease-attached MCP cannot use --ui-extensions");
                }
                let config = ashnazg::HostConfig::from_env()?;
                ashnazg::mcp::serve_stdio_with_extensions(config, true).await
            } else {
                let attachment = mcp_lease.attach()?;
                if attachment.is_some() && (ios_fixture || ios_app.is_some()) {
                    bail!("lease-attached MCP is only available for the Android provider");
                }
                serve_mcp_with_attachment(http, ios_fixture, ios_app, attachment).await
            }
        }
        Some(CommandLine::Rpc { method, params }) => {
            let params: Value =
                serde_json::from_str(&params).context("params must be valid JSON")?;
            if !params.is_object() {
                bail!("RPC params must be a JSON object");
            }
            let config = ashnazg::HostConfig::from_env()?;
            let backend = ashnazg::android::backend::AndroidBackendSet::external(config);
            let result =
                tokio::time::timeout(Duration::from_secs(35), backend.dispatch(&method, params))
                    .await
                    .context("RPC timed out")??;
            println!("{}", serde_json::to_string(&result)?);
            Ok(())
        }
        Some(CommandLine::Install { apk, launch }) => {
            let adb = std::env::var("ASHNAZG_ADB").unwrap_or_else(|_| "adb".into());
            let result = ashnazg::android::backend::AndroidBackendSet::install_with_adb(
                adb,
                &apk,
                launch.is_some(),
                launch.as_deref(),
            )
            .await?;
            println!("{}", serde_json::to_string(&result)?);
            Ok(())
        }
        Some(CommandLine::Up(args)) => match microvm::run(args) {
            Ok(status) if status.success() => Ok(()),
            Ok(status) => microvm::finish(status),
            Err(error) => Err(error),
        },
        Some(CommandLine::LinuxSim(args)) => linux_sim::run(args),
        Some(CommandLine::X86sim(args)) => x86sim::run(args),
    }
}

async fn serve_mcp(
    http: Option<String>,
    ios_fixture: bool,
    ios_app: Option<PathBuf>,
) -> anyhow::Result<()> {
    serve_mcp_with_attachment(http, ios_fixture, ios_app, None).await
}

/// Serves one iOS session until the client leaves. A session without requests
/// is closed early, so that a forgotten client does not keep a simulator.
#[cfg(target_os = "macos")]
async fn serve_ios_session(
    session: std::sync::Arc<ashnazg::ios_fixture::FixtureSession>,
) -> anyhow::Result<()> {
    let serving = ashnazg::mcp::serve_stdio_ios(std::sync::Arc::clone(&session));
    tokio::pin!(serving);
    let result = tokio::select! {
        result = &mut serving => result,
        () = session.wait_abandoned() => {
            tracing::warn!("the iOS session had no requests for too long and is closing");
            // Keep serving, so that a late request gets the reason.
            let (closed, result) = tokio::join!(session.close(), serving);
            closed?;
            return result;
        }
    };
    session.close().await?;
    result
}

async fn serve_mcp_with_attachment(
    http: Option<String>,
    ios_fixture: bool,
    ios_app: Option<PathBuf>,
    attachment: Option<ashnazg::session::SessionAttachment>,
) -> anyhow::Result<()> {
    if ios_fixture && ios_app.is_some() {
        bail!("--ios-fixture and --ios-app are mutually exclusive");
    }
    if ios_fixture && http.is_some() {
        bail!("--ios-fixture serves stdio only");
    }
    if ios_app.is_some() && http.is_some() {
        bail!("--ios-app serves stdio only");
    }
    if ios_fixture {
        #[cfg(target_os = "macos")]
        {
            let session = std::sync::Arc::new(
                ashnazg::ios_fixture::FixtureSession::open(
                    ashnazg::ios_fixture::SessionLaunch::Fixture,
                )
                .await?,
            );
            serve_ios_session(session).await
        }
        #[cfg(not(target_os = "macos"))]
        {
            bail!("--ios-fixture requires macOS with Xcode and an iOS Simulator runtime");
        }
    } else if let Some(manifest_path) = ios_app {
        #[cfg(target_os = "macos")]
        {
            // The manifest is read, parsed and validated before any
            // simulator is created, so wrong paths, digests, bundles and
            // URIs fail without touching the host state.
            let manifest = ashnazg::ios_app::AppManifest::from_json_file(&manifest_path)?;
            let session = std::sync::Arc::new(
                ashnazg::ios_fixture::FixtureSession::open(
                    ashnazg::ios_fixture::SessionLaunch::App(Box::new(manifest)),
                )
                .await?,
            );
            serve_ios_session(session).await
        }
        #[cfg(not(target_os = "macos"))]
        {
            let _ = manifest_path;
            bail!("--ios-app requires macOS with Xcode and an iOS Simulator runtime");
        }
    } else {
        let backend = select_mcp_backend(
            std::env::var_os("ASHNAZG_TOKEN").is_some(),
            std::env::consts::OS,
            std::env::consts::ARCH,
        )?;
        match backend {
            McpBackend::External => {
                let config = ashnazg::HostConfig::from_env()?;
                let lease = attachment
                    .map(|attachment| {
                        ashnazg::mcp::LeaseContext::new(
                            attachment.authority,
                            attachment.handle.fence,
                        )
                    })
                    .transpose()?;
                match (http, lease) {
                    (Some(bind), Some(lease)) => {
                        ashnazg::mcp::serve_http_with_lease(config, &bind, lease).await
                    }
                    (None, Some(lease)) => {
                        ashnazg::mcp::serve_stdio_with_lease(config, false, lease).await
                    }
                    (Some(bind), None) => ashnazg::mcp::serve_http(config, &bind).await,
                    (None, None) => ashnazg::mcp::serve_stdio(config).await,
                }
            }
            McpBackend::Native => {
                if attachment.is_some() {
                    bail!("lease-attached MCP requires the external Android provider");
                }
                match http {
                    Some(bind) => serve_native_http(&bind).await,
                    None => serve_native_stdio().await,
                }
            }
        }
    }
}

async fn initialize_native(
    cancel: CancellationToken,
) -> anyhow::Result<ashnazg::native_session::NativeSession> {
    let result = async {
        let home = std::env::var_os("HOME")
            .map(PathBuf::from)
            .context("native runtime requires an existing HOME directory")?;
        let config = ashnazg::native_bootstrap::config_for_user(
            home,
            ashnazg::build_identity::runtime_source_sha(),
        )?;
        ashnazg::native_bootstrap::start_native(config, cancel).await
    }
    .await;
    if let Err(error) = &result {
        tracing::error!(error = %error, "native runtime initialization failed");
    }
    result
}

struct McpSignals {
    cancellation: CancellationToken,
    stop: CancellationToken,
    task: Option<tokio::task::JoinHandle<()>>,
}

impl McpSignals {
    fn start() -> anyhow::Result<Self> {
        use tokio::signal::unix::{SignalKind, signal};
        // Register before spawning any transport/runtime child, including
        // before the signal task's first poll.
        let mut interrupt = signal(SignalKind::interrupt())?;
        let mut terminate = signal(SignalKind::terminate())?;
        let cancellation = CancellationToken::new();
        let stop = CancellationToken::new();
        let worker_stop = stop.clone();
        let worker_cancel = cancellation.clone();
        let task = tokio::spawn(async move {
            tokio::select! {
                biased;
                _ = worker_stop.cancelled() => {}
                _ = interrupt.recv() => worker_cancel.cancel(),
                _ = terminate.recv() => worker_cancel.cancel(),
            }
        });
        Ok(Self {
            cancellation,
            stop,
            task: Some(task),
        })
    }

    async fn finish(mut self) -> anyhow::Result<()> {
        self.stop.cancel();
        if let Some(task) = self.task.take() {
            task.await.context("MCP signal owner failed")?;
        }
        Ok(())
    }
}

impl Drop for McpSignals {
    fn drop(&mut self) {
        self.stop.cancel();
    }
}

async fn serve_native_stdio() -> anyhow::Result<()> {
    use std::os::fd::AsFd;
    let executable = std::env::current_exe()?;
    let signals = McpSignals::start()?;
    let bridge = ashnazg::stdio_bridge::OwnedStdioBridge::spawn(
        &executable,
        std::io::stdin().as_fd(),
        std::io::stdout().as_fd(),
        signals.cancellation.clone(),
    );
    let mut bridge = match bridge {
        Ok(bridge) => bridge,
        Err(_) => {
            signals.finish().await?;
            bail!("native MCP stdio descriptors or bridge startup unavailable");
        }
    };
    // Keep the transport owner outside the serving unwind boundary, then join
    // it even when protocol construction or polling fails.
    let serving = std::panic::AssertUnwindSafe(async {
        let (read, write) = bridge.take_io()?;
        ashnazg::mcp::serve_initializing_native_io(
            initialize_native,
            read,
            write,
            signals.cancellation.clone(),
        )
        .await
    })
    .catch_unwind()
    .await
    .unwrap_or_else(|_| Err(anyhow::anyhow!("native MCP serving failed")));
    let transport = bridge.shutdown().await.map(|_| ());
    let signal_cleanup = signals.finish().await;
    finish_native(serving, transport, signal_cleanup)
}

async fn serve_native_http(bind: &str) -> anyhow::Result<()> {
    let address = ashnazg::validate_loopback_addr(bind)?;
    let bearer = std::env::var("ASHNAZG_HTTP_TOKEN")
        .context("ASHNAZG_HTTP_TOKEN is required for HTTP MCP")?;
    if bearer.is_empty()
        || bearer.len() > 4096
        || axum::http::HeaderValue::from_str(&bearer).is_err()
    {
        bail!("ASHNAZG_HTTP_TOKEN must be a valid nonempty bounded header value");
    }
    // Binding and bearer validation precede the initializer, so a bad listener
    // cannot acquire artifacts or start a VM.
    let listener = tokio::net::TcpListener::bind(address).await?;
    let bound_address = listener.local_addr()?;
    let signals = McpSignals::start()?;
    tracing::info!(address = %bound_address, endpoint = "/mcp", "native MCP Streamable HTTP listening");
    let serving = std::panic::AssertUnwindSafe(ashnazg::mcp::serve_initializing_native_http(
        initialize_native,
        listener,
        bearer,
        signals.cancellation.clone(),
    ))
    .catch_unwind()
    .await
    .unwrap_or_else(|_| Err(anyhow::anyhow!("native MCP serving failed")));
    let signal_cleanup = signals.finish().await;
    finish_native(serving, Ok(()), signal_cleanup)
}

fn finish_native(
    serving: anyhow::Result<()>,
    transport: anyhow::Result<()>,
    signals: anyhow::Result<()>,
) -> anyhow::Result<()> {
    let mut failures = Vec::new();
    if serving.is_err() {
        failures.push("native MCP serving failed");
    }
    if transport.is_err() {
        failures.push("stdio bridge cleanup failed");
    }
    if signals.is_err() {
        failures.push("MCP signal owner cleanup failed");
    }
    if failures.is_empty() {
        Ok(())
    } else {
        bail!(failures.join("; "))
    }
}

#[cfg(test)]
mod backend_tests {
    use super::*;

    #[test]
    fn explicit_token_presence_selects_external_on_every_platform() {
        for (os, arch) in [
            ("macos", "aarch64"),
            ("linux", "x86_64"),
            ("windows", "x86_64"),
        ] {
            assert_eq!(
                select_mcp_backend(true, os, arch).unwrap(),
                McpBackend::External
            );
        }
    }

    #[test]
    fn absent_token_selects_native_only_on_apple_silicon_macos() {
        assert_eq!(
            select_mcp_backend(false, "macos", "aarch64").unwrap(),
            McpBackend::Native
        );
        for (os, arch) in [
            ("macos", "x86_64"),
            ("linux", "aarch64"),
            ("linux", "x86_64"),
        ] {
            assert!(select_mcp_backend(false, os, arch).is_err());
        }
    }

    #[test]
    fn cli_parses_the_ios_app_manifest_flag() {
        use std::path::Path;
        let parsed =
            Cli::try_parse_from(["ashnazg", "mcp", "--ios-app", "/tmp/meer-app-manifest.json"])
                .expect("--ios-app must parse");
        match parsed.command {
            Some(CommandLine::Mcp { ios_app, .. }) => {
                assert_eq!(
                    ios_app.as_deref(),
                    Some(Path::new("/tmp/meer-app-manifest.json"))
                );
            }
            _ => panic!("expected the mcp subcommand"),
        }
    }

    #[test]
    fn cli_parses_generic_lease_flags_without_changing_legacy_mcp_flags() {
        let parsed = Cli::try_parse_from([
            "ashnazg",
            "mcp",
            "--lease-session-id",
            "0123456789abcdef0123456789abcdef",
            "--lease-generation",
            "2",
            "--lease-owner-id",
            "agent-a",
            "--lease-proof-file",
            "/tmp/lease/proof",
            "--lease-bundle-id",
            "com.example.app.dev",
            "--lease-bundle-digest",
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        ])
        .expect("generic lease flags must parse");
        match parsed.command {
            Some(CommandLine::Mcp { mcp_lease, .. }) => {
                assert_eq!(
                    mcp_lease.session_id.as_deref(),
                    Some("0123456789abcdef0123456789abcdef")
                );
                assert_eq!(mcp_lease.generation, Some(2));
                assert_eq!(mcp_lease.owner_id.as_deref(), Some("agent-a"));
                assert_eq!(mcp_lease.bundle_id.as_deref(), Some("com.example.app.dev"));
                assert!(mcp_lease.is_requested());
            }
            _ => panic!("expected the mcp subcommand"),
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn cli_parses_explicit_linux_ios_lease_identity() {
        let parsed = Cli::try_parse_from([
            "ashnazg",
            "mcp",
            "--linux-ios-root",
            "/tmp/lease/root",
            "--session-id",
            "session",
            "--generation",
            "3",
            "--owner-id",
            "runner",
            "--proof-file",
            "/tmp/lease/proof",
            "--ttl-seconds",
            "600",
        ])
        .expect("Linux iOS lease flags must parse");
        match parsed.command {
            Some(CommandLine::Mcp { linux_ios, .. }) => {
                assert_eq!(linux_ios.root, Some(PathBuf::from("/tmp/lease/root")));
                assert_eq!(linux_ios.session_id.as_deref(), Some("session"));
                assert_eq!(linux_ios.generation, Some(3));
                assert_eq!(linux_ios.owner_id.as_deref(), Some("runner"));
                assert_eq!(
                    linux_ios.proof_file,
                    Some(PathBuf::from("/tmp/lease/proof"))
                );
                assert_eq!(linux_ios.ttl_seconds, 600);
                assert!(linux_ios.is_requested());
            }
            _ => panic!("expected the mcp subcommand"),
        }
    }

    #[tokio::test]
    async fn ios_session_flags_are_mutually_exclusive_and_stdio_only() {
        let both = serve_mcp(None, true, Some(PathBuf::from("app.json"))).await;
        let message = both.unwrap_err().to_string();
        assert!(
            message.contains("mutually exclusive"),
            "two iOS sessions at once must be refused, got: {message}"
        );
        let http_app = serve_mcp(
            Some("127.0.0.1:7778".into()),
            false,
            Some(PathBuf::from("app.json")),
        )
        .await;
        let message = http_app.unwrap_err().to_string();
        assert!(
            message.contains("stdio only"),
            "--ios-app with --http must be refused, got: {message}"
        );
        let http_fixture = serve_mcp(Some("127.0.0.1:7778".into()), true, None).await;
        let message = http_fixture.unwrap_err().to_string();
        assert!(
            message.contains("stdio only"),
            "--ios-fixture with --http must stay refused, got: {message}"
        );
    }

    #[cfg(not(target_os = "macos"))]
    #[tokio::test]
    async fn ios_app_manifest_refuses_to_start_off_macos() {
        let result = serve_mcp(None, false, Some(PathBuf::from("app.json"))).await;
        let message = result.unwrap_err().to_string();
        assert!(
            message.contains("--ios-app requires macOS"),
            "Linux must refuse the app session before any manifest read, got: {message}"
        );
    }

    #[test]
    fn cli_parses_linux_sim_tap_coordinates() {
        let parsed = Cli::try_parse_from(["ashnazg", "linux-sim", "tap", "201", "437"]).unwrap();
        match parsed.command {
            Some(CommandLine::LinuxSim(args)) => {
                assert!(args.root.is_none());
                match args.command {
                    linux_sim::LinuxSimCommand::Tap { x, y } => {
                        assert_eq!((x, y), (201.0, 437.0));
                    }
                    other => panic!("expected tap, got {other:?}"),
                }
            }
            _ => panic!("expected the linux-sim subcommand"),
        }
    }

    #[test]
    fn cli_parses_linux_sim_start_flags() {
        let parsed = Cli::try_parse_from([
            "ashnazg",
            "linux-sim",
            "--root",
            "/research/ios-sim-linux",
            "start",
            "--app",
            "/tmp/Meer.app",
            "--inspector",
            "--metal-guard",
            "--label",
            "smoke",
            "--port",
            "9000",
            "--timeout",
            "60",
        ])
        .unwrap();
        match parsed.command {
            Some(CommandLine::LinuxSim(args)) => {
                assert_eq!(args.root, Some(PathBuf::from("/research/ios-sim-linux")));
                match args.command {
                    linux_sim::LinuxSimCommand::Start(start) => {
                        assert_eq!(start.app, Some(PathBuf::from("/tmp/Meer.app")));
                        assert!(start.inspector && start.metal_guard);
                        assert_eq!(start.label, "smoke");
                        assert_eq!((start.port, start.timeout), (9000, 60));
                    }
                    other => panic!("expected start, got {other:?}"),
                }
            }
            _ => panic!("expected the linux-sim subcommand"),
        }
    }

    #[test]
    fn cli_refuses_app_and_no_app_together() {
        assert!(
            Cli::try_parse_from([
                "ashnazg",
                "linux-sim",
                "start",
                "--app",
                "/tmp/Meer.app",
                "--no-app",
            ])
            .is_err()
        );
    }
}
