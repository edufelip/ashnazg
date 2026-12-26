//! Keep the agent workflows independent of Python modules in the current project.
use crate::suite;
use serde_json::{Value, json};

fn sources() -> Value {
    let mut files = suite::embedded_sources();
    macro_rules! add {
        ($($name:literal),+ $(,)?) => {
            $(files[$name] = Value::from(include_str!(concat!("../scripts/", $name, ".py")));)+
        };
    }
    add!(
        "android_notes",
        "build_android_image",
        "commit_disconnect",
        "compare_journeys",
        "edit_runner",
        "experience/checkpoints",
        "experience/claim_registry",
        "experience/credential_text",
        "experience/detour_fixture",
        "experience/detour_invariant",
        "experience/discrepancy",
        "experience/divergence",
        "experience/duplicate_fetch",
        "experience/durable_result",
        "experience/edit_plan",
        "experience/exploration_fixture",
        "experience/external_results",
        "experience/forbidden_changes",
        "experience/minimize",
        "experience/project_profile",
        "experience/replay",
        "experience/route_coverage",
        "experience/screen_graph",
        "explore_android",
        "frontier",
        "ios_cache_policy",
        "native_audit",
        "notes_service",
        "process_restore",
        "qualification_modes",
        "workflows/__init__",
        "workflows/__main__",
        "workflows/backend",
        "workflows/benchmark",
        "workflows/console",
        "workflows/controls",
        "workflows/developer",
        "workflows/devicepack",
        "workflows/diagnose",
        "workflows/explore",
        "workflows/fleet",
        "workflows/grid",
        "workflows/hybrid",
        "workflows/journeys",
        "workflows/output",
        "workflows/privacy",
        "workflows/regression",
        "workflows/routing",
        "workflows/visual",
        "workflows/warm",
        "x86sim_pool_probe",
    );
    files
}

pub fn run(args: Vec<String>) -> anyhow::Result<()> {
    suite::launch_bundle(sources(), json!({"workflow_argv": args}))
}
