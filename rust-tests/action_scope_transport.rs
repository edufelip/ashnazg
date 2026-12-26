#![cfg(unix)]
//! Drive the actual CLI and MCP transports against an owned recording guest.
use serde_json::{Value, json};
use std::{
    net::SocketAddr,
    process::Stdio,
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    net::TcpListener,
    process::{Child, Command},
    time::{sleep, timeout},
};

const APP: &str = "com.example.demo";
const WAIT: Duration = Duration::from_secs(10);

#[derive(Default)]
struct Recording {
    foreground: String,
    methods: Vec<String>,
}

struct Fixture {
    _home: tempfile::TempDir,
    session_id: String,
    calls: Arc<Mutex<Recording>>,
    guest_task: tokio::task::JoinHandle<()>,
    mcp: Command,
}

impl Drop for Fixture {
    fn drop(&mut self) {
        self.guest_task.abort();
    }
}

impl Fixture {
    async fn new(profile: &str, grants: &[&str], stale: bool) -> Self {
        let home = tempfile::tempdir_in(std::env::temp_dir().canonicalize().unwrap()).unwrap();
        let root = home.path();
        let proof = root.join("proof");
        let command = || {
            let mut command = Command::new(env!("CARGO_BIN_EXE_ashnazg"));
            command
                .kill_on_drop(true)
                .env_clear()
                .current_dir(root)
                .env("ASHNAZG_STATE_ROOT", root.join("state"));
            command
        };
        let mut start = command();
        start
            .args([
                "session",
                "start",
                "--owner-id",
                "supervisor",
                "--backend",
                "adb",
                "--mode",
                "fresh",
                "--client-kind",
                "mcp",
                "--action-scope",
                profile,
                "--allow-package",
                APP,
            ])
            .arg("--worktree")
            .arg(root)
            .arg("--proof-out")
            .arg(&proof);
        for grant in grants {
            start.args(["--allow-operation", grant]);
        }
        let output = timeout(WAIT, start.output()).await.unwrap().unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        let lease: Value = serde_json::from_slice(&output.stdout).unwrap();

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let mut mcp = command();
        mcp.env(
            "ASHNAZG_AGENT_ADDR",
            listener.local_addr().unwrap().to_string(),
        )
        .env("ASHNAZG_TOKEN", "local-guest")
        .env("RUST_LOG", "ashnazg::action_scope=info")
        .args([
            "mcp",
            "--lease-session-id",
            lease["session_id"].as_str().unwrap(),
            "--lease-generation",
            if stale { "99" } else { "1" },
            "--lease-owner-id",
            "supervisor",
            "--lease-proof-file",
        ])
        .arg(proof);
        let calls = Arc::new(Mutex::new(Recording {
            foreground: APP.into(),
            methods: vec![],
        }));
        let state = calls.clone();
        let guest_task = tokio::spawn(async move {
            while let Ok((socket, _)) = listener.accept().await {
                let (reader, mut writer) = socket.into_split();
                let mut lines = BufReader::new(reader).lines();
                while let Ok(Some(line)) = lines.next_line().await {
                    let request: Value = serde_json::from_str(&line).unwrap();
                    let method = request["method"].as_str().unwrap();
                    let result = {
                        let mut record = state.lock().unwrap();
                        record.methods.push(method.into());
                        match method {
                            "scope_foreground" => {
                                json!({"package":record.foreground,"scopeVersion":1})
                            }
                            "scoped_ui_snapshot" if request["params"]["package"] == APP => {
                                json!({"snapshotId":1,"nodes":[{"testId":"com.example.demo:id/status","text":"Saved","password":false}],"truncated":false})
                            }
                            "scoped_ui_act"
                                if request["params"]["package"] == APP
                                    && request["params"]["params"]["action"] == "tap" =>
                            {
                                json!({"settled":true,"dispatch":{"outcome":"accepted"},"snapshot":{"snapshotId":2,"nodes":[]}})
                            }
                            _ => Value::Null,
                        }
                    };
                    let reply = json!({"id":request["id"],"jsonrpc":"2.0","result":result});
                    if writer
                        .write_all(format!("{reply}\n").as_bytes())
                        .await
                        .is_err()
                    {
                        break;
                    }
                }
            }
        });
        Self {
            _home: home,
            session_id: lease["session_id"].as_str().unwrap().to_owned(),
            calls,
            guest_task,
            mcp,
        }
    }

    fn methods(&self) -> Vec<String> {
        self.calls.lock().unwrap().methods.clone()
    }

    async fn stdio(&mut self, tools: &[(&str, Value)]) -> (Vec<Value>, String) {
        let mut child = self
            .mcp
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let mut input = child.stdin.take().unwrap();
        let mut output = BufReader::new(child.stdout.take().unwrap()).lines();
        let mut replies = vec![];
        let mut messages = vec![init(), initialized()];
        messages.extend(
            tools
                .iter()
                .enumerate()
                .map(|(i, (name, args))| tool(i + 2, name, args.clone())),
        );
        for msg in messages {
            input
                .write_all(format!("{msg}\n").as_bytes())
                .await
                .unwrap();
            if msg.get("id").is_none() {
                continue;
            }
            let reply = timeout(WAIT, async {
                while let Some(line) = output.next_line().await.unwrap() {
                    let value: Value = serde_json::from_str(&line).unwrap();
                    if value["id"] == msg["id"] {
                        return value;
                    }
                }
                panic!("MCP closed before replying");
            })
            .await
            .unwrap();
            if msg["id"] == 1 {
                assert!(reply["result"].is_object());
            } else {
                replies.push(reply);
            }
        }
        drop(input);
        let ended = timeout(WAIT, child.wait_with_output())
            .await
            .unwrap()
            .unwrap();
        assert!(
            ended.status.success(),
            "{}",
            String::from_utf8_lossy(&ended.stderr)
        );
        (replies, String::from_utf8(ended.stderr).unwrap())
    }
}

fn init() -> Value {
    json!({"jsonrpc":"2.0","id":1,"method":"initialize",
           "params":{"protocolVersion":"2025-11-25","capabilities":{},
           "clientInfo":{"name":"scope-test","version":"1"}}})
}
fn initialized() -> Value {
    json!({"jsonrpc":"2.0","method":"notifications/initialized"})
}
fn tool(id: usize, name: &str, args: Value) -> Value {
    json!({"jsonrpc":"2.0","id":id,"method":"tools/call","params":{"name":name,"arguments":args}})
}
fn tap() -> Value {
    json!({"action":"tap","target":{"testId":"com.example.demo:id/continue"}})
}
fn denied(reply: &Value, reason: &str) {
    assert!(
        reply["error"].is_object() || reply["result"]["isError"] == true,
        "{reply}"
    );
    assert!(reply.to_string().contains(reason), "{reply}");
}

#[tokio::test]
async fn read_only_stdio_never_stages_an_apk_or_sends_writes() {
    let mut fixture = Fixture::new("read-only", &[], false).await;
    let (replies, audit) = fixture
        .stdio(&[
            ("ui_snapshot", json!({})),
            ("ui_act", tap()),
            (
                "ui_act",
                json!({"action":"type","target":{"testId":"field"},"text":"private-input"}),
            ),
            (
                "ui_act",
                json!({"action":"deep_link","text":"example://private-route"}),
            ),
            ("app_install", json!({"path":"/private-fixture.apk"})),
            (
                "ui_act",
                json!({"action":"tap","target":{"testId":"ok"},"actionScope":"fixture"}),
            ),
        ])
        .await;
    assert_eq!(replies[0]["result"]["structuredContent"]["snapshotId"], 1);
    for reply in &replies[1..5] {
        denied(reply, "action_scope_denied: read_only");
        assert!(reply.to_string().contains("not_attempted"), "{reply}");
    }
    assert!(replies[5]["error"].is_object() || replies[5]["result"]["isError"] == true);
    assert_eq!(
        fixture.methods(),
        ["scope_foreground", "scoped_ui_snapshot"]
    );
    assert!(
        audit.contains("read_only") && audit.contains("allowed"),
        "{audit}"
    );
    for private in [
        APP,
        "private-input",
        "private-route",
        "private-fixture",
        "local-guest",
    ] {
        assert!(!audit.contains(private), "audit contained user data");
    }
}

#[tokio::test]
async fn fixture_stdio_checks_grants_and_rejects_unconfined_reads() {
    let mut fixture = Fixture::new("fixture", &["tap"], false).await;
    let (replies, _) = fixture
        .stdio(&[
            ("ui_act", tap()),
            (
                "ui_act",
                json!({"action":"clear","target":{"text":"field"}}),
            ),
            ("app_logs", json!({})),
            ("ui_screenshot", json!({})),
            ("ui_snapshot", json!({"sinceSnapshotId":1})),
            (
                "ui_act",
                json!({"action":"tap","target":{"id":3,"snapshotId":1}}),
            ),
        ])
        .await;
    assert_eq!(
        replies[0]["result"]["structuredContent"]["dispatch"]["outcome"],
        "accepted"
    );
    for reply in &replies[1..] {
        denied(reply, "action_scope_denied");
    }
    assert_eq!(fixture.methods(), ["scope_foreground", "scoped_ui_act"]);
}

#[tokio::test]
async fn stale_generation_refuses_before_guest_connection() {
    let mut fixture = Fixture::new("fixture", &["tap"], true).await;
    let output = timeout(WAIT, fixture.mcp.output()).await.unwrap().unwrap();
    assert!(!output.status.success());
    assert!(String::from_utf8_lossy(&output.stderr).contains("stale_generation"));
    assert!(fixture.methods().is_empty());
}

async fn body(response: reqwest::Response) -> Value {
    assert!(response.status().is_success());
    let text = response.text().await.unwrap();
    let payload = text
        .lines()
        .rev()
        .find_map(|line| line.strip_prefix("data:"))
        .unwrap_or(&text);
    serde_json::from_str(payload.trim()).unwrap()
}

/// Reads the address that the server logs once it listens, then keeps draining
/// its log so that a full pipe cannot stop it.
async fn listening_address(child: &mut Child) -> SocketAddr {
    let mut log = BufReader::new(child.stderr.take().unwrap()).lines();
    let mut seen = String::new();
    let addr = timeout(WAIT, async {
        while let Some(line) = log.next_line().await.unwrap() {
            if line.contains("MCP Streamable HTTP listening") {
                let field = line
                    .split_whitespace()
                    .find_map(|word| word.strip_prefix("address="));
                return field.unwrap().parse().unwrap();
            }
            seen.push_str(&line);
            seen.push('\n');
        }
        panic!("MCP stopped before it listened: {seen}");
    })
    .await
    .unwrap();
    tokio::spawn(async move { while let Ok(Some(_)) = log.next_line().await {} });
    addr
}

#[tokio::test]
async fn http_denies_cross_app_actions_and_unverified_links() {
    let mut fixture = Fixture::new("fixture", &["tap"], false).await;
    // The server picks the port itself, so no other test can take it first.
    let mut child = fixture
        .mcp
        .env("ASHNAZG_HTTP_TOKEN", "http-secret")
        .env("RUST_LOG", "ashnazg::mcp=info")
        .env("NO_COLOR", "1")
        .args(["--http", "127.0.0.1:0"])
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let addr = listening_address(&mut child).await;
    let client = reqwest::Client::builder()
        .no_proxy()
        .timeout(WAIT)
        .build()
        .unwrap();
    let post = |msg: Value| {
        client
            .post(format!("http://{addr}/mcp"))
            .bearer_auth("http-secret")
            .header("content-type", "application/json")
            .header("accept", "application/json, text/event-stream")
            .body(msg.to_string())
    };
    let response = timeout(WAIT, async {
        loop {
            match post(init()).send().await {
                Ok(response) => return response,
                Err(e) if e.is_connect() => sleep(Duration::from_millis(20)).await,
                Err(e) => panic!("MCP initialization failed {e}"),
            }
        }
    })
    .await
    .unwrap();
    let session = response.headers()["mcp-session-id"].clone();
    let init_result = body(response).await;
    let protocol = init_result["result"]["protocolVersion"].as_str().unwrap();
    let send = |msg| {
        post(msg)
            .header("mcp-session-id", session.clone())
            .header("mcp-protocol-version", protocol)
            .send()
    };
    assert!(send(initialized()).await.unwrap().status().is_success());
    let allowed = body(send(tool(2, "ui_act", tap())).await.unwrap()).await;
    assert_eq!(
        allowed["result"]["structuredContent"]["dispatch"]["outcome"],
        "accepted"
    );
    fixture.calls.lock().unwrap().foreground = "dev.other.app".into();
    let cross = body(send(tool(3, "ui_act", tap())).await.unwrap()).await;
    denied(&cross, "package_denied");
    assert!(!cross.to_string().contains("dev.other.app"));
    let link = json!({"action":"deep_link","text":"other://private"});
    denied(
        &body(send(tool(4, "ui_act", link)).await.unwrap()).await,
        "unsupported",
    );
    assert_eq!(
        fixture.methods(),
        ["scope_foreground", "scoped_ui_act", "scope_foreground"]
    );
    child.kill().await.unwrap();
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn alternate_provider_cannot_ignore_lease_flags() {
    let mut fixture = Fixture::new("read-only", &[], false).await;
    let output = timeout(WAIT, fixture.mcp.args(["--linux-ios-root", "."]).output())
        .await
        .unwrap()
        .unwrap();
    assert!(!output.status.success());
    assert!(String::from_utf8_lossy(&output.stderr).contains("cannot be combined"));
    assert!(fixture.methods().is_empty());
}

#[tokio::test]
async fn goal_tool_reads_only_the_host_contract_and_respects_scope() {
    let mut fixture = Fixture::new("read-only", &[], false).await;
    let root = fixture._home.path();
    for (name, source) in [
        ("goal", include_str!("../examples/workflows/goal/goal.json")),
        (
            "store",
            include_str!("../examples/workflows/goal/store.json"),
        ),
        ("api", include_str!("../examples/workflows/goal/api.json")),
    ] {
        let mut doc: Value = serde_json::from_str(source).unwrap();
        doc["session_id"] = json!(fixture.session_id);
        if name != "goal" {
            doc["observed_ms"] = json!(
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_millis()
            );
        }
        std::fs::write(root.join(format!("{name}.json")), doc.to_string()).unwrap();
    }
    fixture.mcp.arg("--goal-dir").arg(root);
    let (responses, _) = fixture
        .stdio(&[
            ("verify_goal", json!({"run_id":"wrong"})),
            ("verify_goal", json!({"run_id":"trial-42","after":[]})),
            ("verify_goal", json!({"run_id":"trial-42"})),
        ])
        .await;
    assert!(responses[0].to_string().contains("unknown goal"));
    assert!(responses[1]["error"].is_object() || responses[1]["result"]["isError"] == true);
    assert!(
        responses[2]["result"].to_string().contains("passed"),
        "{responses:?}"
    );
    assert!(!responses[2].to_string().contains("Published"));
    assert_eq!(
        fixture.methods(),
        ["scope_foreground", "scoped_ui_snapshot"]
    );
}
