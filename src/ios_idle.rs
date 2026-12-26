//! When an iOS session counts as abandoned.
//!
//! The host decides. It counts from the end of the last request, never while
//! one runs, and then closes the bridge and deletes the simulator. The bridge
//! test only has a later limit of its own, for a host that stops answering
//! without closing the connection.

use std::{
    sync::{Mutex, MutexGuard, PoisonError},
    time::Duration,
};
use tokio::time::{Instant, sleep};

/// A session without any request for this long is closed.
pub const IDLE_LIMIT: Duration = Duration::from_secs(900);
/// How much longer the bridge waits, so that it never gives up first.
pub const BRIDGE_GRACE: Duration = Duration::from_secs(120);

pub struct IdleClock {
    limit: Duration,
    state: Mutex<State>,
}

struct State {
    running: usize,
    last_end: Instant,
}

/// Marks one request as running until it is dropped, also when it is cancelled.
pub struct Running<'a>(&'a IdleClock);

impl Drop for Running<'_> {
    fn drop(&mut self) {
        let mut state = self.0.state();
        state.running -= 1;
        state.last_end = Instant::now();
    }
}

impl IdleClock {
    pub fn new(limit: Duration) -> Self {
        Self {
            limit,
            state: Mutex::new(State {
                running: 0,
                last_end: Instant::now(),
            }),
        }
    }

    pub fn limit(&self) -> Duration {
        self.limit
    }

    pub fn start(&self) -> Running<'_> {
        self.state().running += 1;
        Running(self)
    }

    /// Time left before the session is idle for too long; zero when it is.
    pub fn remaining(&self) -> Duration {
        let state = self.state();
        if state.running > 0 {
            return self.limit;
        }
        self.limit.saturating_sub(state.last_end.elapsed())
    }

    /// Returns once no request has run for the whole limit.
    pub async fn expired(&self) {
        loop {
            let remaining = self.remaining();
            if remaining.is_zero() {
                return;
            }
            sleep(remaining).await;
        }
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::time::timeout;

    const LIMIT: Duration = Duration::from_millis(400);

    #[tokio::test]
    async fn a_session_in_use_outlives_the_limit_and_an_idle_one_ends() {
        let clock = IdleClock::new(LIMIT);
        let started = Instant::now();
        for _ in 0..12 {
            sleep(Duration::from_millis(50)).await;
            drop(clock.start());
            assert!(!clock.remaining().is_zero());
        }
        assert!(started.elapsed() > LIMIT);

        let last_request = Instant::now();
        timeout(Duration::from_secs(10), clock.expired())
            .await
            .expect("an abandoned session must end");
        assert!(last_request.elapsed() >= LIMIT - Duration::from_millis(1));
    }

    #[tokio::test]
    async fn a_running_request_is_never_idle() {
        let clock = IdleClock::new(Duration::from_millis(100));
        let running = clock.start();
        assert!(
            timeout(Duration::from_millis(400), clock.expired())
                .await
                .is_err()
        );
        let ended = Instant::now();
        drop(running);
        timeout(Duration::from_secs(10), clock.expired())
            .await
            .expect("the limit starts when the request ends");
        assert!(ended.elapsed() >= Duration::from_millis(99));
    }
}
