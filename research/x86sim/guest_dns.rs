// Ashnazg extension for the private x86Sim 0.13.1 mDNS service.
// Only the two public guest-flow origins are warmed. No host DNS changes.
use super::dns::{self, Lookup, Record};
use std::sync::Mutex;
use std::time::{Duration, Instant};

const A: u16 = 1;
const ORIGINS: [&str; 2] = ["api.dev.guiabrecho.com.br", "storage.googleapis.com"];
static ANSWERS: [Mutex<Option<Answer>>; 2] = [Mutex::new(None), Mutex::new(None)];

struct Answer {
    expires: Instant,
    records: Vec<Record>,
}

impl Answer {
    fn new(start: Instant, records: Vec<Record>) -> Option<Self> {
        if !records.iter().any(|r| r.rtype == A && r.rdata.len() == 4) {
            return None;
        }
        // Bound the entire chain by the earliest expiry, including aliases.
        let ttl = records.iter().map(|r| r.ttl).min()?.min(60);
        (ttl > 0).then(|| Self {
            expires: start + Duration::from_secs(ttl.into()),
            records,
        })
    }

    fn remaining(&self, now: Instant) -> Option<Vec<Record>> {
        let ttl = self.expires.checked_duration_since(now)?.as_secs() as u32;
        if ttl == 0 {
            return None;
        }
        let mut records = self.records.clone();
        for record in &mut records {
            record.ttl = ttl;
        }
        Some(records)
    }
}

fn origin(host: &str) -> Option<usize> {
    let name = host.strip_suffix('.').unwrap_or(host);
    ORIGINS.iter().position(|x| name.eq_ignore_ascii_case(x))
}

pub fn cached(host: &str, kind: u16) -> Option<Vec<Record>> {
    if kind != A {
        return None;
    }
    let slot = origin(host)?;
    let records = ANSWERS[slot]
        .lock()
        .ok()?
        .as_ref()?
        .remaining(Instant::now())?;
    tracing::debug!(target: "x86sim_core::services::mdns", "guest DNS cache hit {} A ttl={}", ORIGINS[slot], records[0].ttl);
    Some(records)
}

pub fn start(conf: &'static dns::Conf) {
    for (slot, host) in ORIGINS.iter().enumerate() {
        std::thread::spawn(move || loop {
            let start = Instant::now();
            let mut delay = 5;
            match dns::resolve(conf, host, A) {
                Lookup::Records(records) if !records.is_empty() => {
                    let answer = Answer::new(start, records);
                    if let Some(entry) = &answer {
                        delay = (entry
                            .expires
                            .saturating_duration_since(Instant::now())
                            .as_secs()
                            / 2)
                        .clamp(2, 30);
                    }
                    *ANSWERS[slot].lock().unwrap() = answer;
                }
                Lookup::NxDomain => *ANSWERS[slot].lock().unwrap() = None,
                // No data or a resolver timeout. Never renew a previous TTL.
                Lookup::Records(_) => {}
            }
            std::thread::sleep(Duration::from_secs(delay));
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn record(rtype: u16, ttl: u32) -> Record {
        Record {
            owner: "example.invalid.".into(),
            rtype,
            ttl,
            rdata: vec![192, 0, 2, 1],
        }
    }

    #[test]
    fn only_exact_origins() {
        assert_eq!(origin("API.DEV.GUIABRECHO.COM.BR."), Some(0));
        assert_eq!(origin("storage.googleapis.com"), Some(1));
        assert_eq!(origin("other.storage.googleapis.com"), None);
        assert_eq!(origin("storage.googleapis.com.."), None);
        assert_eq!(cached(ORIGINS[0], 28), None);
    }

    #[test]
    fn alias_and_query_time_limit_ttl() {
        let start = Instant::now();
        let a = Answer::new(start, vec![record(5, 10), record(A, 3600)]).unwrap();
        let records = a.remaining(start + Duration::from_millis(3600)).unwrap();
        assert!(records.iter().all(|r| r.ttl == 6));
        assert_eq!(a.remaining(start + Duration::from_secs(10)), None);
        assert_eq!(a.remaining(start + Duration::from_secs(80)), None);
    }

    #[test]
    fn only_positive_cacheable_answers() {
        let now = Instant::now();
        assert!(Answer::new(now, vec![]).is_none());
        assert!(Answer::new(now, vec![record(A, 0)]).is_none());
        assert!(Answer::new(now, vec![record(5, 30)]).is_none());
        assert!(Answer::new(now, vec![record(5, 0), record(A, 30)]).is_none());
    }
}
