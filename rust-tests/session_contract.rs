use std::fs;
use std::path::Path;

use ashnazg::session_contract::{SessionStatus, normalize_status};
use serde_json::Value;

fn fixtures() -> impl Iterator<Item = (String, Value)> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/session-contract");
    let mut entries = fs::read_dir(root)
        .unwrap()
        .map(|entry| {
            let entry = entry.unwrap();
            let name = entry.file_name().to_string_lossy().into_owned();
            let value: Value = serde_json::from_slice(&fs::read(entry.path()).unwrap()).unwrap();
            (name, value)
        })
        .collect::<Vec<_>>();
    entries.sort_by(|left, right| left.0.cmp(&right.0));
    entries.into_iter()
}

#[test]
fn shared_valid_status_fixtures_parse_and_serialize_canonically() {
    let mut count = 0;
    for (name, value) in fixtures().filter(|(name, _)| name.starts_with("valid-status")) {
        count += 1;
        let status = SessionStatus::from_value(value.clone())
            .unwrap_or_else(|error| panic!("{name} was rejected by Rust: {error}"));
        let serialized = status.to_value().unwrap();
        assert_eq!(serialized, normalize_status(&value).unwrap(), "{name}");
        assert_eq!(
            SessionStatus::from_value(serialized).unwrap(),
            status,
            "{name}"
        );
    }
    assert!(count >= 3, "expected shared valid status fixtures");
}

#[test]
fn shared_invalid_status_fixtures_are_rejected() {
    let mut count = 0;
    for (name, value) in fixtures().filter(|(name, _)| name.starts_with("invalid-status")) {
        count += 1;
        assert!(
            SessionStatus::from_value(value).is_err(),
            "{name} unexpectedly passed Rust validation"
        );
    }
    assert!(count >= 7, "expected shared invalid status fixtures");
}
