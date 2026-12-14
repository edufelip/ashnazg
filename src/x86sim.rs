//! `ashnazg x86sim`: entry point for the bundled Linux/x86_64 trial harness.
//!
//! `trial`, `qualify` and `session` run the harness's Python scripts, and
//! `check` and `list` run its `engine` helper. The harness is found from
//! `ASHNAZG_X86SIM_HOME`, a `research/x86sim` checkout, or an installed
//! `share/ashnazg/x86sim`. The command replaces itself with the harness
//! process via `exec`, so signals and exit codes reach it directly and no
//! shell parses the arguments.

use std::{
    env,
    ffi::{OsStr, OsString},
    fs,
    os::unix::{fs::MetadataExt, process::CommandExt},
    path::{Path, PathBuf},
    process::Command,
};

use anyhow::{Context, Result, bail};
use clap::{Args, Subcommand};

const ROOT_ENV: &str = "X86SIM_TRIAL_ROOT";
const HOME_ENV: &str = "ASHNAZG_X86SIM_HOME";
const CHECKOUT_HARNESS: &str = "research/x86sim";
const INSTALLED_HARNESS: &str = "../share/ashnazg/x86sim";
const PYTHON: &str = "python3";

const HELP: &str = "\
Drive the bundled x86sim trial harness (Linux/x86_64 hosts only).

Usage: ashnazg x86sim [--root DIR] <verb> [args...]

The trial root holds private experiment state. It must be a real directory
that you own, with mode 0700. --root defaults to $X86SIM_TRIAL_ROOT.
The harness is found at $ASHNAZG_X86SIM_HOME, then beside the installed binary
in share/ashnazg/x86sim, then in the checkout containing the binary.

Verbs:
  trial [args...]     run trial.py with the arguments unchanged
  qualify [args...]   run qualify.py with the arguments unchanged
  session <command>   run session.py; its commands are:
                        start       boot the simulator session
                        install     install an app into the session
                        launch      launch an installed app
                        tap, tap-id, swipe, type, key  send input
                        openurl     open a deep link
                        tree        dump the accessibility tree
                        status      report session state
                        screenshot  save a screenshot of the session
                        stop        stop the session
                      session.py owns the arguments of each command.
  check               run engine check (takes no arguments)
  list                run engine device list (takes no arguments)
  help                print this help
";

#[derive(Debug, Args)]
#[command(arg_required_else_help = true, after_help = HELP)]
pub struct X86simArgs {
    /// Private trial root: a real directory you own, with mode 0700.
    #[arg(long, env = "X86SIM_TRIAL_ROOT", value_name = "DIR")]
    pub root: Option<PathBuf>,
    #[command(subcommand)]
    pub command: Option<X86simCommand>,
}

#[derive(Debug, Subcommand)]
pub enum X86simCommand {
    /// A verb and its arguments, passed on unchanged.
    #[command(external_subcommand)]
    Verb(Vec<OsString>),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Verb {
    Trial,
    Qualify,
    Session,
    Check,
    List,
}

impl Verb {
    fn parse(word: &OsStr) -> Result<Self> {
        match word.to_str() {
            Some("trial") => Ok(Self::Trial),
            Some("qualify") => Ok(Self::Qualify),
            Some("session") => Ok(Self::Session),
            Some("check") => Ok(Self::Check),
            Some("list") => Ok(Self::List),
            _ => bail!(
                "unsupported x86sim verb `{}`; expected trial, qualify, session, check, list or help",
                word.to_string_lossy()
            ),
        }
    }
}

/// The program and arguments that replace this process, plus the trial root
/// exported to it. Kept as data so the mapping can be tested without `exec`.
#[derive(Debug, Eq, PartialEq)]
struct Plan {
    program: OsString,
    args: Vec<OsString>,
    root: PathBuf,
}

impl Plan {
    fn command(&self) -> Command {
        let mut command = Command::new(&self.program);
        command.args(&self.args).env(ROOT_ENV, &self.root);
        command
    }
}

pub fn run(args: X86simArgs) -> Result<()> {
    let words = match args.command {
        Some(X86simCommand::Verb(words)) => words,
        None => bail!("missing verb; see `ashnazg x86sim --help`"),
    };
    if words.first().is_some_and(|word| word == "help") {
        print!("{HELP}");
        return Ok(());
    }
    ensure_supported(env::consts::OS, env::consts::ARCH)?;
    let exe_dir = env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf));
    // SAFETY: geteuid has no preconditions and cannot fail.
    let euid = unsafe { libc::geteuid() };
    let plan = prepare(
        &words,
        args.root.as_deref(),
        env::var_os(HOME_ENV).as_deref(),
        exe_dir.as_deref(),
        euid,
    )?;
    Err(exec(&plan))
}

/// Replaces this process with the harness. Returns only if the exec fails.
fn exec(plan: &Plan) -> anyhow::Error {
    let error = plan.command().exec();
    anyhow::Error::new(error).context(format!("cannot start {}", plan.program.to_string_lossy()))
}

fn ensure_supported(os: &str, arch: &str) -> Result<()> {
    if os != "linux" || arch != "x86_64" {
        bail!("`ashnazg x86sim` requires a Linux/x86_64 host; this host is {os}/{arch}");
    }
    Ok(())
}

fn prepare(
    words: &[OsString],
    root: Option<&Path>,
    harness_home: Option<&OsStr>,
    exe_dir: Option<&Path>,
    euid: u32,
) -> Result<Plan> {
    let (verb, rest) = words
        .split_first()
        .context("missing verb; see `ashnazg x86sim --help`")?;
    let verb = Verb::parse(verb)?;
    let harness = resolve_harness(harness_home, exe_dir)?;
    let root = validate_root(root, euid)?;
    let (program, args) = match verb {
        Verb::Trial | Verb::Qualify | Verb::Session => {
            let script = match verb {
                Verb::Trial => "trial.py",
                Verb::Qualify => "qualify.py",
                _ => "session.py",
            };
            let script = require_file(harness.join(script))?;
            let mut args = vec![script.into_os_string()];
            args.extend(rest.iter().cloned());
            (OsString::from(PYTHON), args)
        }
        Verb::Check | Verb::List => {
            if !rest.is_empty() {
                bail!("`ashnazg x86sim {}` takes no arguments", word_of(verb));
            }
            let engine = require_file(harness.join("engine"))?;
            let engine_args: &[&str] = if verb == Verb::Check {
                &["check"]
            } else {
                &["device", "list"]
            };
            (
                engine.into_os_string(),
                engine_args.iter().map(OsString::from).collect(),
            )
        }
    };
    Ok(Plan {
        program,
        args,
        root,
    })
}

fn word_of(verb: Verb) -> &'static str {
    match verb {
        Verb::Trial => "trial",
        Verb::Qualify => "qualify",
        Verb::Session => "session",
        Verb::Check => "check",
        Verb::List => "list",
    }
}

fn resolve_harness(home: Option<&OsStr>, exe_dir: Option<&Path>) -> Result<PathBuf> {
    if let Some(home) = home {
        let path = Path::new(home);
        if !path.is_dir() {
            bail!("{HOME_ENV} is not a directory: {}", path.display());
        }
        return fs::canonicalize(path)
            .with_context(|| format!("cannot resolve {HOME_ENV} {}", path.display()));
    }
    if let Some(installed) = exe_dir
        .map(|dir| dir.join(INSTALLED_HARNESS))
        .filter(|candidate| candidate.is_dir())
    {
        return fs::canonicalize(&installed)
            .with_context(|| format!("cannot resolve {}", installed.display()));
    }
    if let Some(start) = exe_dir {
        let checkout = start
            .ancestors()
            .map(|dir| dir.join(CHECKOUT_HARNESS))
            .find(|candidate| candidate.is_dir());
        if let Some(checkout) = checkout {
            return fs::canonicalize(&checkout)
                .with_context(|| format!("cannot resolve {}", checkout.display()));
        }
    }
    bail!(
        "no x86sim harness found: set {HOME_ENV}, build in a checkout containing {CHECKOUT_HARNESS}, \
         or install share/ashnazg/x86sim beside the binary"
    )
}

fn require_file(path: PathBuf) -> Result<PathBuf> {
    if !path.is_file() {
        bail!("x86sim harness is missing {}", path.display());
    }
    Ok(path)
}

fn validate_root(root: Option<&Path>, euid: u32) -> Result<PathBuf> {
    let root = root
        .with_context(|| format!("x86sim needs a trial root: pass --root DIR or set {ROOT_ENV}"))?;
    let shown = root.display();
    let meta =
        fs::symlink_metadata(root).with_context(|| format!("trial root {shown} does not exist"))?;
    if meta.file_type().is_symlink() {
        bail!("trial root {shown} must not be a symlink");
    }
    if !meta.is_dir() {
        bail!("trial root {shown} must be a directory");
    }
    if meta.uid() != euid {
        bail!("trial root {shown} must be owned by the current user");
    }
    let mode = meta.mode() & 0o7777;
    if mode != 0o700 {
        bail!("trial root {shown} must have mode 0700, found {mode:o}");
    }
    fs::canonicalize(root).with_context(|| format!("cannot resolve trial root {shown}"))
}

#[cfg(test)]
mod tests {
    use std::{
        fs::Permissions,
        os::unix::fs::{PermissionsExt, symlink},
    };

    use clap::Parser;
    use serde_json::{Value, json};
    use tempfile::TempDir;

    use super::*;

    const STAND_IN: &str = r#"#!/usr/bin/env python3
import json, os, sys
root = os.environ.get("X86SIM_TRIAL_ROOT", "")
name = os.path.basename(sys.argv[0])
with open(os.path.join(root, "seen-" + name + ".json"), "w") as seen:
    json.dump({"argv": sys.argv[1:], "root": root}, seen)
for arg in sys.argv[1:]:
    if arg.startswith("exit:"):
        sys.exit(int(arg[5:]))
"#;

    #[derive(Parser)]
    struct Probe {
        #[command(flatten)]
        args: X86simArgs,
    }

    fn words(items: &[&str]) -> Vec<OsString> {
        items.iter().map(OsString::from).collect()
    }

    fn private_root(at: &Path) -> PathBuf {
        fs::create_dir_all(at).unwrap();
        fs::set_permissions(at, Permissions::from_mode(0o700)).unwrap();
        at.to_path_buf()
    }

    fn stand_in_harness(at: &Path) -> PathBuf {
        fs::create_dir_all(at).unwrap();
        for name in ["trial.py", "qualify.py", "session.py", "engine"] {
            let path = at.join(name);
            fs::write(&path, STAND_IN).unwrap();
            fs::set_permissions(&path, Permissions::from_mode(0o755)).unwrap();
        }
        at.to_path_buf()
    }

    fn seen(root: &Path, name: &str) -> Value {
        let text = fs::read_to_string(root.join(format!("seen-{name}.json"))).unwrap();
        serde_json::from_str(&text).unwrap()
    }

    fn euid_of(path: &Path) -> u32 {
        fs::metadata(path).unwrap().uid()
    }

    #[test]
    fn x86sim_home_override_wins_over_checkout() {
        let base = TempDir::new().unwrap();
        let home = stand_in_harness(&base.path().join("override"));
        fs::create_dir_all(base.path().join("repo/research/x86sim")).unwrap();

        let found = resolve_harness(Some(home.as_os_str()), None).unwrap();

        assert_eq!(found, fs::canonicalize(&home).unwrap());
    }

    #[test]
    fn x86sim_home_must_exist_and_does_not_fall_back() {
        let base = TempDir::new().unwrap();
        fs::create_dir_all(base.path().join("repo/research/x86sim")).unwrap();
        let missing = base.path().join("missing");

        let error = resolve_harness(Some(missing.as_os_str()), None).unwrap_err();

        assert!(error.to_string().contains("ASHNAZG_X86SIM_HOME"), "{error}");
    }

    #[test]
    fn checkout_is_found_from_the_executable() {
        let base = TempDir::new().unwrap();
        let checkout = base.path().join("repo/research/x86sim");
        fs::create_dir_all(&checkout).unwrap();
        let cwd = base.path().join("repo/a/b");
        fs::create_dir_all(&cwd).unwrap();

        let found = resolve_harness(None, Some(&cwd)).unwrap();

        assert_eq!(found, fs::canonicalize(&checkout).unwrap());
    }

    #[test]
    fn installed_share_is_found_beside_the_binary() {
        let base = TempDir::new().unwrap();
        let installed = base.path().join("prefix/share/ashnazg/x86sim");
        fs::create_dir_all(base.path().join("research/x86sim")).unwrap();
        fs::create_dir_all(&installed).unwrap();
        let exe_dir = base.path().join("prefix/bin");
        fs::create_dir_all(&exe_dir).unwrap();

        let found = resolve_harness(None, Some(&exe_dir)).unwrap();

        assert_eq!(found, fs::canonicalize(&installed).unwrap());
    }

    #[test]
    fn absent_harness_is_rejected() {
        let base = TempDir::new().unwrap();
        let exe_dir = base.path().join("bin");
        fs::create_dir_all(&exe_dir).unwrap();

        let error = resolve_harness(None, Some(&exe_dir)).unwrap_err();

        assert!(
            error.to_string().contains("no x86sim harness found"),
            "{error}"
        );
    }

    #[test]
    fn trial_root_must_be_a_private_real_directory() {
        let base = TempDir::new().unwrap();
        let euid = euid_of(base.path());
        let private = private_root(&base.path().join("private"));

        let missing = validate_root(Some(&base.path().join("missing")), euid).unwrap_err();
        assert!(missing.to_string().contains("does not exist"), "{missing}");

        let file = base.path().join("file");
        fs::write(&file, "").unwrap();
        fs::set_permissions(&file, Permissions::from_mode(0o700)).unwrap();
        let not_dir = validate_root(Some(&file), euid).unwrap_err();
        assert!(
            not_dir.to_string().contains("must be a directory"),
            "{not_dir}"
        );

        let link = base.path().join("link");
        symlink(&private, &link).unwrap();
        let linked = validate_root(Some(&link), euid).unwrap_err();
        assert!(linked.to_string().contains("symlink"), "{linked}");

        let open = base.path().join("open");
        fs::create_dir_all(&open).unwrap();
        fs::set_permissions(&open, Permissions::from_mode(0o755)).unwrap();
        let shared = validate_root(Some(&open), euid).unwrap_err();
        assert!(shared.to_string().contains("mode 0700"), "{shared}");

        let foreign = validate_root(Some(&private), euid.wrapping_add(1)).unwrap_err();
        assert!(
            foreign.to_string().contains("owned by the current user"),
            "{foreign}"
        );

        let none = validate_root(None, euid).unwrap_err();
        assert!(none.to_string().contains("--root"), "{none}");

        assert_eq!(
            validate_root(Some(&private), euid).unwrap(),
            fs::canonicalize(&private).unwrap()
        );
    }

    #[test]
    fn unsupported_verbs_are_rejected_before_anything_else() {
        let base = TempDir::new().unwrap();
        for verb in ["install", "Trial", "start", ""] {
            let error =
                prepare(&words(&[verb]), None, None, None, euid_of(base.path())).unwrap_err();
            assert!(
                error.to_string().contains("unsupported x86sim verb"),
                "{error}"
            );
        }
    }

    #[test]
    fn trial_and_qualify_forward_arguments_unchanged() {
        let base = TempDir::new().unwrap();
        let harness = stand_in_harness(&base.path().join("harness"));
        let root = private_root(&base.path().join("trial"));
        let euid = euid_of(&root);
        let spaced = ["a b", "", "--flag=x y", "exit:0"];

        for (verb, script) in [("trial", "trial.py"), ("qualify", "qualify.py")] {
            let mut argv = vec![verb];
            argv.extend(spaced);
            let plan = prepare(
                &words(&argv),
                Some(&root),
                Some(harness.as_os_str()),
                None,
                euid,
            )
            .unwrap();

            assert_eq!(plan.program, OsString::from("python3"));
            assert_eq!(
                plan.args[0],
                harness
                    .canonicalize()
                    .unwrap()
                    .join(script)
                    .into_os_string()
            );
            assert_eq!(plan.args[1..], words(&spaced));

            let status = plan.command().status().unwrap();
            assert_eq!(status.code(), Some(0));
            assert_eq!(
                seen(&root, script),
                json!({"argv": spaced, "root": fs::canonicalize(&root).unwrap()})
            );
        }
    }

    #[test]
    fn session_maps_to_session_py_with_arguments_unchanged() {
        let base = TempDir::new().unwrap();
        let harness = stand_in_harness(&base.path().join("harness"));
        let root = private_root(&base.path().join("trial"));
        let euid = euid_of(&root);
        let argv = ["start", "--name", "two words", "exit:5"];

        let mut verb_and_args = vec!["session"];
        verb_and_args.extend(argv);
        let plan = prepare(
            &words(&verb_and_args),
            Some(&root),
            Some(harness.as_os_str()),
            None,
            euid,
        )
        .unwrap();
        assert_eq!(
            plan.args[0],
            harness
                .canonicalize()
                .unwrap()
                .join("session.py")
                .into_os_string()
        );
        assert_eq!(plan.args[1..], words(&argv));

        let status = plan.command().status().unwrap();
        assert_eq!(
            status.code(),
            Some(5),
            "the harness exit code must propagate"
        );
        assert_eq!(seen(&root, "session.py")["argv"], json!(argv));
    }

    #[test]
    fn check_and_list_map_to_the_engine_helper() {
        let base = TempDir::new().unwrap();
        let harness = stand_in_harness(&base.path().join("harness"));
        let root = private_root(&base.path().join("trial"));
        let euid = euid_of(&root);

        let check = prepare(
            &words(&["check"]),
            Some(&root),
            Some(harness.as_os_str()),
            None,
            euid,
        )
        .unwrap();
        assert_eq!(
            check.program,
            harness
                .canonicalize()
                .unwrap()
                .join("engine")
                .into_os_string()
        );
        assert_eq!(check.args, words(&["check"]));
        assert!(check.command().status().unwrap().success());
        assert_eq!(seen(&root, "engine")["argv"], json!(["check"]));

        let list = prepare(
            &words(&["list"]),
            Some(&root),
            Some(harness.as_os_str()),
            None,
            euid,
        )
        .unwrap();
        assert_eq!(list.args, words(&["device", "list"]));
        assert!(list.command().status().unwrap().success());
        assert_eq!(seen(&root, "engine")["argv"], json!(["device", "list"]));
    }

    #[test]
    fn check_and_list_reject_extra_arguments() {
        let base = TempDir::new().unwrap();
        let harness = stand_in_harness(&base.path().join("harness"));
        let root = private_root(&base.path().join("trial"));

        let error = prepare(
            &words(&["list", "--json"]),
            Some(&root),
            Some(harness.as_os_str()),
            None,
            euid_of(&root),
        )
        .unwrap_err();

        assert!(error.to_string().contains("takes no arguments"), "{error}");
    }

    #[test]
    fn missing_harness_script_is_rejected() {
        let base = TempDir::new().unwrap();
        let harness = stand_in_harness(&base.path().join("harness"));
        fs::remove_file(harness.join("session.py")).unwrap();
        let root = private_root(&base.path().join("trial"));

        let error = prepare(
            &words(&["session", "start"]),
            Some(&root),
            Some(harness.as_os_str()),
            None,
            euid_of(&root),
        )
        .unwrap_err();

        assert!(error.to_string().contains("session.py"), "{error}");
    }

    #[test]
    fn missing_or_unsafe_root_stops_before_the_harness_runs() {
        let base = TempDir::new().unwrap();
        let harness = stand_in_harness(&base.path().join("harness"));
        let open = base.path().join("open");
        fs::create_dir_all(&open).unwrap();
        fs::set_permissions(&open, Permissions::from_mode(0o755)).unwrap();

        let no_root = prepare(
            &words(&["trial"]),
            None,
            Some(harness.as_os_str()),
            None,
            euid_of(base.path()),
        )
        .unwrap_err();
        assert!(no_root.to_string().contains("trial root"), "{no_root}");

        let unsafe_root = prepare(
            &words(&["trial"]),
            Some(&open),
            Some(harness.as_os_str()),
            None,
            euid_of(&open),
        )
        .unwrap_err();
        assert!(
            unsafe_root.to_string().contains("mode 0700"),
            "{unsafe_root}"
        );
    }

    #[test]
    fn harness_exit_codes_propagate_through_the_plan() {
        let base = TempDir::new().unwrap();
        let harness = stand_in_harness(&base.path().join("harness"));
        let root = private_root(&base.path().join("trial"));

        let plan = prepare(
            &words(&["qualify", "exit:7"]),
            Some(&root),
            Some(harness.as_os_str()),
            None,
            euid_of(&root),
        )
        .unwrap();

        assert_eq!(plan.command().status().unwrap().code(), Some(7));
    }

    #[test]
    fn root_is_read_from_the_x86sim_trial_root_environment() {
        use clap::CommandFactory;
        let cmd = Probe::command();
        let root = cmd.get_arguments().find(|a| a.get_id() == "root").unwrap();
        assert_eq!(root.get_env(), Some(OsStr::new(ROOT_ENV)));
    }

    #[test]
    fn trailing_arguments_after_the_verb_are_not_parsed_by_x86sim() {
        let parsed = Probe::try_parse_from([
            "probe",
            "--root",
            "/private/root",
            "trial",
            "a b",
            "--help",
            "--root",
            "/other",
        ])
        .unwrap();

        assert_eq!(parsed.args.root, Some(PathBuf::from("/private/root")));
        match parsed.args.command {
            Some(X86simCommand::Verb(words)) => {
                assert_eq!(
                    words,
                    vec![
                        OsString::from("trial"),
                        OsString::from("a b"),
                        OsString::from("--help"),
                        OsString::from("--root"),
                        OsString::from("/other"),
                    ]
                );
            }
            None => panic!("the verb was not captured"),
        }
    }

    #[test]
    fn help_describes_the_session_commands() {
        for command in ["start", "install", "launch", "input", "screenshot", "stop"] {
            assert!(
                HELP.contains(command),
                "help must mention session {command}"
            );
        }
    }

    #[test]
    fn requires_a_linux_x86_64_host() {
        assert!(ensure_supported("linux", "x86_64").is_ok());
        assert!(ensure_supported("macos", "aarch64").is_err());
        assert!(ensure_supported("linux", "aarch64").is_err());
    }
}
