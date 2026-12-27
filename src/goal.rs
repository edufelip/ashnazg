//! Independent, supervisor-provided goal evidence for a single leased run.
//! Nothing in the tool request can select a file, a target or an expectation.
use crate::session::LeaseFence;
use anyhow::{Result, ensure};
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    fs::OpenOptions,
    io::Read,
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const MAX_BYTES: u64 = 1 << 20;
const MAX_AGE_MS: u64 = 30_000;

#[derive(Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Record {
    key: String,
    revision: u64,
    value: String,
}

#[derive(Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Effect {
    operation: String,
    key: String,
    revision: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Contract {
    schema: u8,
    session_id: String,
    generation: u64,
    run_id: String,
    actor: String,
    test_id: String,
    text: String,
    before: Vec<Record>,
    after: Vec<Record>,
    effects: Vec<Effect>,
}

#[derive(Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Witness<T> {
    session_id: String,
    generation: u64,
    run_id: String,
    actor: String,
    observed_ms: u64,
    source: String,
    complete: bool,
    data: T,
}

#[derive(Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct State {
    reopened: bool,
    before: Vec<Record>,
    after: Vec<Record>,
}

#[derive(PartialEq, Eq)]
pub(crate) struct Evidence {
    store: Witness<State>,
    api: Witness<Vec<Effect>>,
}

pub(crate) struct Goal {
    directory: PathBuf,
    expected: Contract,
}

fn read<T: DeserializeOwned>(path: &Path) -> Result<T> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let meta = file.metadata()?;
    ensure!(
        meta.is_file() && meta.len() <= MAX_BYTES,
        "invalid goal file"
    );
    let mut data = Vec::new();
    file.take(MAX_BYTES + 1).read_to_end(&mut data)?;
    ensure!(data.len() as u64 <= MAX_BYTES, "oversize goal file");
    serde_json::from_slice(&data).map_err(|_| anyhow::anyhow!("invalid goal document"))
}

fn unique(rows: &[Record]) -> bool {
    let mut seen = BTreeSet::new();
    rows.iter()
        .all(|row| !row.key.trim().is_empty() && seen.insert(&row.key))
}

impl Contract {
    fn validate(&self, session: &str, generation: u64) -> Result<()> {
        ensure!(
            self.schema == 1 && self.session_id == session && self.generation == generation,
            "goal belongs to a different session"
        );
        ensure!(
            !self.actor.trim().is_empty()
                && !self.run_id.trim().is_empty()
                && self
                    .test_id
                    .split_once(":id/")
                    .is_some_and(|(pkg, resource)| {
                        crate::host::valid_package_name(pkg)
                            && !resource.is_empty()
                            && resource
                                .bytes()
                                .all(|b| b.is_ascii_alphanumeric() || b == b'_')
                    })
                && !self.text.is_empty()
                && unique(&self.before)
                && unique(&self.after)
                && self
                    .effects
                    .iter()
                    .all(|e| !e.operation.trim().is_empty() && !e.key.trim().is_empty()),
            "invalid goal contract"
        );
        Ok(())
    }

    fn matches<T>(&self, input: &Witness<T>, source: &str, now: u64) -> bool {
        input.complete
            && input.source == source
            && input.session_id == self.session_id
            && input.generation == self.generation
            && input.actor == self.actor
            && input.run_id == self.run_id
            && now
                .checked_sub(input.observed_ms)
                .is_some_and(|age| age <= MAX_AGE_MS)
    }

    fn check(&self, evidence: &Evidence, snapshot: &Value, now: u64) -> Value {
        let store = &evidence.store;
        let api = &evidence.api;
        if !self.matches(store, "store", now)
            || !self.matches(api, "api", now)
            || !store.data.reopened
        {
            return inconclusive("unverified_observer");
        }
        let Some(nodes) = snapshot["nodes"].as_array() else {
            return inconclusive("missing_snapshot");
        };
        if snapshot["truncated"] != false
            || snapshot["snapshotId"].as_u64().is_none()
            || nodes.iter().any(|n| !n.is_object())
        {
            return inconclusive("incomplete_snapshot");
        }
        let mut targets = nodes
            .iter()
            .filter(|node| node["testId"].as_str() == Some(&self.test_id));
        let node = targets.next();
        if targets.next().is_some() {
            return inconclusive("ambiguous_target");
        }
        let ui =
            node.is_some_and(|n| n["password"] == false && n["text"].as_str() == Some(&self.text));
        let state = self.before == store.data.before && self.after == store.data.after;
        let effects = self.effects == api.data;
        json!({"status": if ui && state && effects {"passed"} else {"failed"},
            "ui": ui, "persisted": state, "effects": effects, "snapshotId":snapshot["snapshotId"]})
    }
}

pub(crate) fn inconclusive(reason: &str) -> Value {
    json!({"status":"inconclusive","reason":reason})
}

impl Goal {
    pub(crate) fn load(path: &Path, lease: &LeaseFence) -> Result<Self> {
        let directory = path.canonicalize()?;
        let expected: Contract = read(&directory.join("goal.json"))?;
        expected.validate(&lease.session_id, lease.generation)?;
        Ok(Self {
            directory,
            expected,
        })
    }

    pub(crate) fn accepts(&self, id: &str) -> bool {
        self.expected.run_id == id
    }

    pub(crate) fn observe(&self) -> Option<Evidence> {
        Some(Evidence {
            store: read(&self.directory.join("store.json")).ok()?,
            api: read(&self.directory.join("api.json")).ok()?,
        })
    }

    pub(crate) fn verify(&self, before: Option<Evidence>, snapshot: &Value) -> Value {
        let Some(evidence) = before else {
            return inconclusive("missing_observer");
        };
        if self.observe().as_ref() != Some(&evidence) {
            return inconclusive("observation_changed");
        }
        let Ok(now) = SystemTime::now().duration_since(UNIX_EPOCH) else {
            return inconclusive("clock_error");
        };
        self.expected
            .check(&evidence, snapshot, now.as_millis() as u64)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    #[test]
    fn independent_controls_reject_five_hundred_corruptions() {
        let mut expected: Contract =
            serde_json::from_str(include_str!("../examples/workflows/goal/goal.json")).unwrap();
        expected.validate("example", 1).unwrap();
        assert!(expected.validate("example", 2).is_err());
        for i in 0..500 {
            let mut e = Evidence {
                store: serde_json::from_str(include_str!("../examples/workflows/goal/store.json"))
                    .unwrap(),
                api: serde_json::from_str(include_str!("../examples/workflows/goal/api.json"))
                    .unwrap(),
            };
            expected.run_id = format!("trial-{i}");
            e.store.run_id.clone_from(&expected.run_id);
            e.api.run_id.clone_from(&expected.run_id);
            expected.after[0].value = format!("published-{i}");
            e.store.data.after[0]
                .value
                .clone_from(&expected.after[0].value);
            let mut ui = json!({"truncated":false,"snapshotId":i+1,"nodes":[{"testId":expected.test_id,"text":"Saved","password":false}]});
            assert_eq!(expected.check(&e, &ui, 5)["status"], "passed");
            match i % 16 {
                0 => e.store.data.after[0].revision += i + 1,
                1 => {
                    e.store.data.after.pop();
                }
                2 => e.api.data.clear(),
                3 => e.api.data.push(Effect {
                    operation: "delete".into(),
                    key: "other".into(),
                    revision: i,
                }),
                4 => e.api.actor = format!("other{i}"),
                5 => e.store.generation += i + 1,
                6 => e.store.data.reopened = false,
                7 => e.api.complete = false,
                8 => e.store.data.before.clear(),
                9 => e.api.run_id.clear(),
                10 => ui["truncated"] = json!(true),
                11 => ui["nodes"][0]["text"] = json!("Wrong"),
                12 => {
                    let duplicate = ui["nodes"][0].clone();
                    ui["nodes"].as_array_mut().unwrap().push(duplicate);
                }
                13 => e.store.source = "ui".into(),
                14 => e.api.observed_ms = u64::MAX,
                _ => e.api.session_id.clear(),
            }
            assert_ne!(expected.check(&e, &ui, 5)["status"], "passed");
            assert_ne!(expected.check(&e, &ui, MAX_AGE_MS + 2)["status"], "passed");
        }
    }

    #[test]
    fn changes_during_snapshot_never_pass() {
        let directory = tempfile::tempdir().unwrap();
        let goal = Goal {
            directory: directory.path().to_owned(),
            expected: serde_json::from_str(include_str!("../examples/workflows/goal/goal.json"))
                .unwrap(),
        };
        let ui = json!({"snapshotId":1,"truncated":false,"nodes":[{"testId":goal.expected.test_id,"text":"Saved","password":false}]});
        assert_eq!(
            goal.verify(goal.observe(), &ui)["reason"],
            "missing_observer"
        );
        std::fs::write(
            directory.path().join("store.json"),
            include_str!("../examples/workflows/goal/store.json"),
        )
        .unwrap();
        let path = directory.path().join("api.json");
        let api = include_str!("../examples/workflows/goal/api.json");
        std::fs::write(&path, api).unwrap();
        let before = goal.observe();
        assert_eq!(
            goal.verify(goal.observe(), &ui)["reason"],
            "unverified_observer"
        );
        std::fs::write(&path, api.replace("update", "delete")).unwrap();
        assert_eq!(goal.verify(before, &ui)["reason"], "observation_changed");
    }

    #[test]
    fn no_links_duplicate_fields_or_large_documents() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("records");
        std::fs::write(&path, r#"{"key":"a","key":"b","value":"x","revision":1}"#).unwrap();
        assert!(read::<Record>(&path).is_err());
        std::fs::write(&path, "[]").unwrap();
        let link = dir.path().join("link");
        symlink(&path, &link).unwrap();
        assert!(read::<Vec<Effect>>(&link).is_err());
        std::fs::File::create(&path)
            .unwrap()
            .set_len(MAX_BYTES + 1)
            .unwrap();
        assert!(read::<Value>(&path).is_err());
    }
}
