use std::{
    mem::MaybeUninit,
    net::SocketAddr,
    sync::{
        Arc,
        atomic::{AtomicU64, Ordering},
    },
    time::{Duration, Instant},
};

use serde_json::{Value, json};
use socket2::SockRef;
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    net::TcpStream,
    sync::Mutex,
    time::timeout,
};
use zeroize::Zeroizing;

const MAX_MESSAGE_BYTES: usize = 8 * 1024 * 1024;
const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
const RPC_TIMEOUT: Duration = Duration::from_secs(30);

#[derive(Debug, thiserror::Error)]
pub enum GuestError {
    #[error("action_scope_denied: {0}")]
    ScopeDenied(&'static str),
    #[error("invalid UI parameters, request was not dispatched")]
    InvalidParams,
    #[error("guest connection failed")]
    Connect(#[source] std::io::Error),
    #[error("guest RPC timed out")]
    Timeout,
    #[error("guest connection failed")]
    Io(#[source] std::io::Error),
    #[error("guest message exceeds 8 MiB limit")]
    TooLarge,
    #[error("guest returned malformed JSON-RPC response")]
    Malformed,
    #[error("guest response ID did not match request")]
    Correlation,
    #[error("guest RPC error {code}: {message}")]
    Remote {
        code: i64,
        message: String,
        data: Option<Value>,
    },
    #[error("guest response omitted result")]
    MissingResult,
}

#[derive(Clone)]
pub struct GuestClient {
    addr: SocketAddr,
    token: Arc<String>,
    next_id: Arc<AtomicU64>,
    stream: Arc<Mutex<Option<BufReader<TcpStream>>>>,
    request_lock: Arc<Mutex<()>>,
    rpc_timeout: Duration,
}

impl GuestClient {
    pub fn new(addr: SocketAddr, token: String) -> Self {
        Self::with_timeout(addr, token, RPC_TIMEOUT)
    }

    fn with_timeout(addr: SocketAddr, token: String, rpc_timeout: Duration) -> Self {
        Self {
            addr,
            token: Arc::new(token),
            next_id: Arc::new(AtomicU64::new(1)),
            stream: Arc::new(Mutex::new(None)),
            request_lock: Arc::new(Mutex::new(())),
            rpc_timeout,
        }
    }

    pub async fn call(&self, method: &str, params: Value) -> Result<Value, GuestError> {
        self.call_checked(method, params, || Ok(())).await
    }

    /// Recheck leased requests after the socket queue and connect await points,
    /// before writing any bytes. A rejected request is never retried.
    pub(crate) async fn call_checked(
        &self,
        method: &str,
        params: Value,
        before_write: impl FnOnce() -> Result<(), GuestError>,
    ) -> Result<Value, GuestError> {
        if !params.is_object() {
            return Err(GuestError::Malformed);
        }
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let mut request = json!({"jsonrpc":"2.0","id":id,"token":self.token.as_str(),"method":method,"params":params});
        let mut bytes =
            Zeroizing::new(serde_json::to_vec(&request).map_err(|_| GuestError::Malformed)?);
        request["token"] = Value::Null;
        drop(request);
        if bytes.len() + 1 > MAX_MESSAGE_BYTES {
            return Err(GuestError::TooLarge);
        }
        bytes.push(b'\n');

        let started = Instant::now();
        let _single_flight = timeout(self.rpc_timeout, self.request_lock.lock())
            .await
            .map_err(|_| GuestError::Timeout)?;
        // Nothing of this request has been written yet, so using a fresh
        // connection here is its first send and never a retry.
        let mut reader = self.stream.lock().await.take().filter(is_reusable);
        if reader.is_none() {
            let remaining = self.rpc_timeout.saturating_sub(started.elapsed());
            if remaining.is_zero() {
                return Err(GuestError::Timeout);
            }
            let socket = timeout(
                CONNECT_TIMEOUT.min(remaining),
                TcpStream::connect(self.addr),
            )
            .await
            .map_err(|_| GuestError::Timeout)?
            .map_err(GuestError::Connect)?;
            socket.set_nodelay(true).map_err(GuestError::Io)?;
            reader = Some(BufReader::new(socket));
        }
        let mut reader = reader.expect("stream initialized");
        let remaining = self.rpc_timeout.saturating_sub(started.elapsed());
        if remaining.is_zero() {
            return Err(GuestError::Timeout);
        }
        let result = timeout(remaining, async {
            before_write()?;
            reader
                .get_mut()
                .write_all(&bytes)
                .await
                .map_err(GuestError::Io)?;
            reader.get_mut().flush().await.map_err(GuestError::Io)?;
            let mut response = Vec::with_capacity(1024);
            loop {
                let available = reader.fill_buf().await.map_err(GuestError::Io)?;
                if available.is_empty() {
                    return Err(GuestError::Io(std::io::Error::new(
                        std::io::ErrorKind::UnexpectedEof,
                        "guest closed connection",
                    )));
                }
                let newline = available.iter().position(|b| *b == b'\n');
                let count = newline.map_or(available.len(), |i| i + 1);
                if response.len() + count > MAX_MESSAGE_BYTES {
                    return Err(GuestError::TooLarge);
                }
                response.extend_from_slice(&available[..count]);
                reader.consume(count);
                if newline.is_some() {
                    break;
                }
            }
            if response.last() == Some(&b'\n') {
                response.pop();
            }
            let parsed: Value =
                serde_json::from_slice(&response).map_err(|_| GuestError::Malformed)?;
            if parsed.get("jsonrpc").and_then(Value::as_str) != Some("2.0") {
                return Err(GuestError::Malformed);
            }
            if parsed.get("id") != Some(&json!(id)) {
                return Err(GuestError::Correlation);
            }
            if parsed.get("error").is_some() && parsed.get("result").is_some() {
                return Err(GuestError::Malformed);
            }
            if let Some(error) = parsed.get("error") {
                let code = error
                    .get("code")
                    .and_then(Value::as_i64)
                    .filter(|code| i32::try_from(*code).is_ok())
                    .ok_or(GuestError::Malformed)?;
                let message = error
                    .get("message")
                    .and_then(Value::as_str)
                    .ok_or(GuestError::Malformed)?;
                return Err(GuestError::Remote {
                    code,
                    message: message.to_owned(),
                    data: error.get("data").cloned(),
                });
            }
            parsed
                .get("result")
                .cloned()
                .ok_or(GuestError::MissingResult)
        })
        .await
        .unwrap_or(Err(GuestError::Timeout));
        if matches!(&result, Ok(_) | Err(GuestError::Remote { .. })) {
            *self.stream.lock().await = Some(reader);
        }
        result
    }
}

/// A kept connection may carry another request only while it is open and silent.
/// The agent closes a connection after two idle minutes. Ask the kernel instead
/// of `TcpStream::try_read`: Tokio answers that from cached readiness, which
/// misses a close that the runtime has not polled yet.
fn is_reusable(reader: &BufReader<TcpStream>) -> bool {
    reader.buffer().is_empty()
        && matches!(
            SockRef::from(reader.get_ref()).peek(&mut [MaybeUninit::uninit()]),
            Err(error) if error.kind() == std::io::ErrorKind::WouldBlock
        )
}

#[cfg(test)]
mod tests {
    use super::{GuestClient, GuestError};
    use serde_json::{Value, json};
    use std::{
        io::{BufRead, Write},
        sync::mpsc,
    };
    use tokio::{
        io::{AsyncBufReadExt, BufReader},
        net::TcpListener,
        sync::oneshot,
        time::Duration,
    };

    #[tokio::test]
    async fn queued_dispatch_rechecks_authorization_before_writing() {
        use std::cell::Cell;
        use tokio::io::AsyncReadExt;
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let client = GuestClient::new(listener.local_addr().unwrap(), "token".into());
        let busy = client.request_lock.lock().await;
        let revoked = Cell::new(false);
        let request = client.call_checked("scoped_ui_act", json!({}), || {
            assert!(revoked.get(), "authorization ran before the queue cleared");
            Err(GuestError::ScopeDenied("lease_invalid"))
        });
        tokio::pin!(request);
        tokio::select! {
            biased;
            _ = &mut request => panic!("request skipped the queue"),
            _ = std::future::ready(()) => revoked.set(true)
        }
        drop(busy);
        assert!(matches!(
            request.await,
            Err(GuestError::ScopeDenied("lease_invalid"))
        ));
        let (mut socket, _) = listener.accept().await.unwrap();
        let mut bytes = Vec::new();
        socket.read_to_end(&mut bytes).await.unwrap();
        assert!(bytes.is_empty());
    }

    #[tokio::test]
    async fn queued_request_has_a_bounded_deadline_and_is_not_sent() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let (received_tx, received_rx) = oneshot::channel();
        let server = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let mut reader = BufReader::new(socket);
            let mut line = String::new();
            reader.read_line(&mut line).await.unwrap();
            received_tx.send(()).unwrap();
            let mut next_line = String::new();
            assert!(
                tokio::time::timeout(Duration::from_millis(150), reader.read_line(&mut next_line))
                    .await
                    .is_err(),
                "a queued request must not reach the occupied connection"
            );
        });
        let client = GuestClient::with_timeout(addr, "token".into(), Duration::from_secs(2));
        let mut queued_client = client.clone();
        queued_client.rpc_timeout = Duration::from_millis(50);
        let first = tokio::spawn({
            let client = client.clone();
            async move { client.call("ui_act", json!({"action":"tap"})).await }
        });
        received_rx.await.unwrap();
        assert!(matches!(
            queued_client.call("ui_snapshot", json!({})).await,
            Err(GuestError::Timeout)
        ));
        server.await.unwrap();
        assert!(first.await.unwrap().is_err());
    }

    /// What a scripted agent does on one connection after its replies.
    enum After {
        /// Close the idle connection when the test says so.
        Close,
        /// Send these bytes unasked, then stay open.
        Stray(&'static [u8]),
        /// Read one more request and close without answering it.
        DropNext,
    }

    /// A blocking agent on its own thread, so it makes progress while the
    /// client's runtime does not. Each script entry is one connection: answer
    /// that many requests, then misbehave once the test calls `misbehave`.
    struct Agent {
        addr: std::net::SocketAddr,
        go: mpsc::Sender<()>,
        done: mpsc::Receiver<()>,
        requests: mpsc::Receiver<(usize, Value)>,
    }

    impl Agent {
        fn start(script: Vec<(usize, After)>) -> Self {
            let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
            let addr = listener.local_addr().unwrap();
            let (go, wait) = mpsc::channel();
            let (finished, done) = mpsc::channel();
            let (seen, requests) = mpsc::channel();
            std::thread::spawn(move || {
                for (connection, (replies, after)) in script.into_iter().enumerate() {
                    let (mut socket, _) = listener.accept().unwrap();
                    let mut lines = std::io::BufReader::new(socket.try_clone().unwrap()).lines();
                    let read = |lines: &mut dyn Iterator<Item = std::io::Result<String>>| {
                        let request: Value = serde_json::from_str(&lines.next()?.ok()?).unwrap();
                        seen.send((connection, request.clone())).ok()?;
                        Some(request)
                    };
                    for _ in 0..replies {
                        let Some(request) = read(&mut lines) else {
                            return;
                        };
                        let reply = json!({"jsonrpc":"2.0","id":request["id"],"result":{}});
                        socket.write_all(format!("{reply}\n").as_bytes()).unwrap();
                    }
                    if let After::DropNext = after {
                        read(&mut lines);
                        continue;
                    }
                    if wait.recv().is_err() {
                        return;
                    }
                    match after {
                        After::Stray(bytes) => {
                            socket.write_all(bytes).unwrap();
                            finished.send(()).unwrap();
                            // Record anything that still arrives here.
                            while read(&mut lines).is_some() {}
                        }
                        _ => {
                            socket.shutdown(std::net::Shutdown::Both).unwrap();
                            drop((socket, lines));
                            finished.send(()).unwrap();
                        }
                    }
                }
            });
            Self {
                addr,
                go,
                done,
                requests,
            }
        }

        /// Blocks this thread, and with it a current-thread runtime, until the
        /// agent is done. The client cannot have polled the event afterwards.
        fn misbehave(&self) {
            self.go.send(()).unwrap();
            self.done.recv_timeout(Duration::from_secs(5)).unwrap();
        }

        /// Connection number, method and token of each request received.
        fn received(&self) -> Vec<(usize, String, String)> {
            self.requests
                .try_iter()
                .map(|(connection, request)| {
                    let field = |name: &str| request[name].as_str().unwrap().to_owned();
                    (connection, field("method"), field("token"))
                })
                .collect()
        }
    }

    fn request(connection: usize, method: &str) -> (usize, String, String) {
        (connection, method.into(), "token".into())
    }

    #[tokio::test]
    async fn idle_close_moves_the_next_call_to_a_fresh_connection() {
        let agent = Agent::start(vec![(1, After::Close), (1, After::Close)]);
        let client = GuestClient::new(agent.addr, "token".into());
        client.call("ui_snapshot", json!({})).await.unwrap();
        agent.misbehave();
        // The usual case: the runtime has seen the close long before the call.
        tokio::time::sleep(Duration::from_millis(50)).await;
        client.call("ui_act", json!({})).await.unwrap();
        // The new connection carries the token again, and the action went once.
        assert_eq!(
            agent.received(),
            [request(0, "ui_snapshot"), request(1, "ui_act")]
        );
    }

    #[tokio::test]
    async fn idle_close_is_seen_before_the_runtime_has_polled_it() {
        let agent = Agent::start(vec![(1, After::Close), (1, After::Close)]);
        let client = GuestClient::new(agent.addr, "token".into());
        client.call("ui_snapshot", json!({})).await.unwrap();
        // No await point between the close and the call: Tokio's cached
        // readiness still says that there is nothing to read.
        agent.misbehave();
        client.call("ui_act", json!({})).await.unwrap();
        assert_eq!(
            agent.received(),
            [request(0, "ui_snapshot"), request(1, "ui_act")]
        );
    }

    #[tokio::test]
    async fn unexpected_bytes_discard_the_idle_connection() {
        // The second request on a fresh client has ID 2, so without the check
        // this forged reply would be taken as the answer to the action.
        let forged = b"{\"jsonrpc\":\"2.0\",\"id\":2,\"result\":{\"forged\":true}}\n";
        let agent = Agent::start(vec![(1, After::Stray(forged)), (1, After::Close)]);
        let client = GuestClient::new(agent.addr, "token".into());
        client.call("ui_snapshot", json!({})).await.unwrap();
        agent.misbehave();
        let reply = client.call("ui_act", json!({})).await.unwrap();
        assert_eq!(reply, json!({}));
        assert_eq!(
            agent.received(),
            [request(0, "ui_snapshot"), request(1, "ui_act")]
        );
    }

    #[tokio::test]
    async fn connection_lost_during_a_call_is_never_resent() {
        let agent = Agent::start(vec![(1, After::DropNext), (1, After::Close)]);
        let client = GuestClient::new(agent.addr, "token".into());
        client.call("ui_snapshot", json!({})).await.unwrap();
        assert!(matches!(
            client.call("ui_act", json!({})).await,
            Err(GuestError::Io(_))
        ));
        client.call("ui_snapshot", json!({})).await.unwrap();
        assert_eq!(
            agent.received(),
            [
                request(0, "ui_snapshot"),
                request(0, "ui_act"),
                request(1, "ui_snapshot")
            ]
        );
    }

    #[tokio::test]
    async fn close_just_after_the_check_fails_without_a_resend() {
        let agent = Agent::start(vec![(1, After::Close), (1, After::Close)]);
        let client = GuestClient::new(agent.addr, "token".into());
        client.call("ui_snapshot", json!({})).await.unwrap();
        // `before_write` runs between the check and the first written byte.
        let result = client
            .call_checked("ui_act", json!({}), || {
                agent.misbehave();
                Ok(())
            })
            .await;
        assert!(matches!(result, Err(GuestError::Io(_))));
        client.call("ui_snapshot", json!({})).await.unwrap();
        assert_eq!(
            agent.received(),
            [request(0, "ui_snapshot"), request(1, "ui_snapshot")]
        );
    }

    #[tokio::test]
    async fn agent_that_is_gone_fails_promptly() {
        let agent = Agent::start(vec![(1, After::Close)]);
        let client = GuestClient::new(agent.addr, "token".into());
        client.call("ui_snapshot", json!({})).await.unwrap();
        agent.misbehave();
        // The script is over, so the listener closes with its thread.
        while agent.go.send(()).is_ok() {
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        let started = std::time::Instant::now();
        assert!(matches!(
            client.call("ui_act", json!({})).await,
            Err(GuestError::Connect(_))
        ));
        assert!(started.elapsed() < Duration::from_secs(1));
    }
}
