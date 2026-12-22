//! One-step live Android exploration behind an owner-issued fixture lease.
//!
//! The explorer deliberately exposes one observation or one tap per process.
//! A controller can spend its own budget between invocations while the lease,
//! foreground package and guest-side observation token fence every action.

use anyhow::{Context, Result, bail, ensure};
use clap::Args;
use serde_json::{Value, json};

use crate::{
    GuestError, HostConfig,
    android::scoped,
    session::{Backend, LeaseAuthority, Operation, SessionFenceArgs, SessionMode},
};

const MAX_PACKAGE_BYTES: usize = 255;
const MAX_TEST_ID_BYTES: usize = 384;
const MAX_NODES: usize = 10_000;

#[derive(Debug, Args)]
pub struct ExploreStepArgs {
    #[command(flatten)]
    pub fence: SessionFenceArgs,
    #[arg(long)]
    pub package: String,
    /// An exact semantic test ID to tap. Omit this flag to capture an
    /// observation that can be supplied to a later step.
    #[arg(long)]
    pub tap: Option<String>,
    /// The single-use observation token returned by a prior step.
    #[arg(long)]
    pub observation: Option<String>,
}

pub async fn run(args: ExploreStepArgs) -> Result<()> {
    validate_package(&args.package)?;
    let tap = match (args.tap.as_deref(), args.observation.as_deref()) {
        (Some(id), Some(observation)) => {
            ensure!(
                is_supported_test_id(id, &args.package),
                "invalid test ID for this package"
            );
            ensure!(is_uuid_v4_lower(observation), "invalid observation token");
            Some((id, observation))
        }
        (None, None) => None,
        _ => bail!("--tap and --observation must be supplied together"),
    };

    let authority = LeaseAuthority::from_user_state()?;
    let proof = crate::session::read_private_proof(&args.fence.proof_file)?;
    let fence = authority.authenticate(
        &args.fence.session_id,
        args.fence.generation,
        &args.fence.owner_id,
        &proof,
    )?;
    let handle = authority.assert_current(&fence, Operation::Assert)?;
    let scope = handle
        .action_scope
        .as_ref()
        .context("exploration requires an explicit fixture action scope")?;
    ensure!(
        handle.backend == Backend::Adb && handle.mode == SessionMode::Fresh,
        "exploration requires a fresh adb lease"
    );
    ensure!(
        scope.is_exact_fixture_tap(&args.package),
        "exploration requires one package and only a tap grant"
    );
    let guard = authority.begin_operation(
        &fence,
        if tap.is_some() {
            Operation::Input
        } else {
            Operation::Tree
        },
    )?;
    let config = HostConfig::from_env()?;
    let result = scoped::explore(&config.guest, &guard, scope, &args.package, tap)
        .await
        .map_err(safe_guest_error)?;
    let value = if tap.is_some() {
        normalize_tap_result(result)?
    } else {
        normalize_observation(result, &args.package)?
    };
    println!("{}", serde_json::to_string(&value)?);
    Ok(())
}

fn safe_guest_error(error: GuestError) -> anyhow::Error {
    match error {
        GuestError::ScopeDenied(reason) => anyhow::anyhow!("exploration denied: {reason}"),
        _ => anyhow::anyhow!("exploration guest request failed"),
    }
}

fn validate_package(package: &str) -> Result<()> {
    ensure!(
        (3..=MAX_PACKAGE_BYTES).contains(&package.len())
            && package.contains('.')
            && crate::host::valid_package_name(package),
        "package is not a valid Android package ID"
    );
    Ok(())
}

fn valid_name(name: &str) -> bool {
    (1..=128).contains(&name.len())
        && name
            .bytes()
            .next()
            .is_some_and(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
        && name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'.' | b'-'))
}

fn is_uuid_v4_lower(value: &str) -> bool {
    if value.len() != 36
        || value.as_bytes()[14] != b'4'
        || !matches!(value.as_bytes()[19], b'8'..=b'b')
    {
        return false;
    }
    value.as_bytes().iter().enumerate().all(|(index, byte)| {
        if matches!(index, 8 | 13 | 18 | 23) {
            *byte == b'-'
        } else {
            byte.is_ascii_digit() || matches!(byte, b'a'..=b'f')
        }
    })
}

fn normalize_observation(value: Value, package: &str) -> Result<Value> {
    let observation = value["observation"]
        .as_str()
        .filter(|token| is_uuid_v4_lower(token))
        .context("invalid guest observation token")?;
    ensure!(value["truncated"] == false, "incomplete guest observation");
    let nodes = value["nodes"]
        .as_array()
        .context("guest observation omitted nodes")?;
    ensure!(nodes.len() <= MAX_NODES, "too many guest nodes");
    let mut normalized = Vec::with_capacity(nodes.len());
    for node in nodes {
        let test_id = node["testId"]
            .as_str()
            .context("guest node omitted testId")?;
        ensure!(
            !test_id.is_empty() && test_id.len() <= MAX_TEST_ID_BYTES,
            "guest node has an invalid testId"
        );
        // Ignore framework identifiers. Keep repeated IDs for the controller
        // to reject ambiguous markers and approved tap targets.
        if !is_supported_test_id(test_id, package) {
            continue;
        }
        ensure!(
            node["enabled"].is_boolean()
                && node["clickable"].is_boolean()
                && node["password"].is_boolean(),
            "invalid guest node flags"
        );
        normalized.push(json!({"testId":test_id, "enabled":node["enabled"],
             "clickable":node["clickable"], "password":node["password"]}));
    }
    Ok(json!({"observation":observation,"truncated":false,"nodes":normalized}))
}

fn normalize_tap_result(value: Value) -> Result<Value> {
    ensure!(
        value["dispatch"]["outcome"] == "accepted",
        "guest tap was not accepted"
    );
    ensure!(value["settled"] == true, "guest tap did not settle");
    Ok(json!({"dispatch":{"outcome":"accepted"},"settled":true}))
}

fn is_supported_test_id(test_id: &str, package: &str) -> bool {
    if test_id.len() > MAX_TEST_ID_BYTES {
        return false;
    }
    if let Some((qualified, name)) = test_id.split_once(":id/") {
        qualified == package && valid_name(name)
    } else {
        valid_name(test_id)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_only_lowercase_uuid_v4() {
        assert!(is_uuid_v4_lower("123e4567-e89b-42d3-a456-426614174000"));
        assert!(!is_uuid_v4_lower("123E4567-e89b-42d3-a456-426614174000"));
        assert!(!is_uuid_v4_lower("123e4567-e89b-12d3-a456-426614174000"));
    }

    #[test]
    fn observation_normalization_discards_extra_metadata() {
        let result = normalize_observation(json!({
            "observation":"123e4567-e89b-42d3-a456-426614174000",
            "truncated":false,
            "screen":"private",
            "nodes":[
                {"testId":"continue","enabled":true,"clickable":true,"password":false,"text":"private"},
                {"testId":"continue","enabled":true,"clickable":true,"password":false},
                {"testId":"android:id/content","enabled":true,"clickable":true,"password":false},
                {"testId":"other.app:id/nope","enabled":true,"clickable":true,"password":false}
            ]
        }), "com.example.demo").unwrap();
        assert_eq!(result["nodes"].as_array().unwrap().len(), 2);
        assert_eq!(
            result["nodes"][1],
            json!({"testId":"continue","enabled":true,"clickable":true,"password":false})
        );
        assert!(result["screen"].is_null());
    }

    #[test]
    fn rejects_incomplete_or_malformed_observations() {
        let mut snapshot = json!({
            "observation":"123e4567-e89b-42d3-a456-426614174000",
            "truncated":true, "nodes":[]
        });
        assert!(normalize_observation(snapshot.clone(), "demo.example").is_err());
        snapshot["truncated"] = json!(false);
        snapshot["nodes"] =
            json!([{"testId":"next","enabled":1,"clickable":true,"password":false}]);
        assert!(normalize_observation(snapshot, "demo.example").is_err());
    }

    #[test]
    fn tap_receipt_must_be_accepted_and_settled() {
        assert!(
            normalize_tap_result(json!({
                "dispatch":{"outcome":"accepted"},"settled":true,"extra":"drop"
            }))
            .is_ok()
        );
        assert!(
            normalize_tap_result(json!({
                "dispatch":{"outcome":"rejected"},"settled":true
            }))
            .is_err()
        );
        assert!(
            normalize_tap_result(json!({
                "dispatch":{"outcome":"accepted"},"settled":false
            }))
            .is_err()
        );
    }
}
