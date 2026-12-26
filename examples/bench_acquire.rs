//! Measurement only: one acquisition, then warm ones, against the published v0.3.1 release.
//! Usage: bench_acquire ROOT WARM_COUNT DEADLINE_SECONDS
use ashnazg::runtime_acquire::acquire_runtime;
use std::{
    path::PathBuf,
    time::{Duration, Instant},
};
use tokio_util::sync::CancellationToken;

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().collect();
    let warm: usize = args[2].parse().unwrap();
    let limit = Duration::from_secs(args[3].parse().unwrap());
    for index in 0..=warm {
        let began = Instant::now();
        let result = acquire_runtime(
            PathBuf::from(&args[1]),
            "0.3.1".into(),
            "509a74a329529f764f8fef955f45c04eed3e02cc".into(),
            Instant::now() + limit,
            CancellationToken::new(),
        )
        .await;
        let seconds = began.elapsed().as_secs_f64();
        match result {
            Ok(found) => eprintln!(
                "PHASE {} {seconds:.5}",
                if found.cache_hit { "warm" } else { "cold" }
            ),
            Err(error) => {
                eprintln!("PHASE failed {seconds:.4}\nFAILED {error:#}");
                std::process::exit(3);
            }
        }
        if index == 0 {
            let mut usage: libc::rusage = unsafe { std::mem::zeroed() };
            unsafe { libc::getrusage(libc::RUSAGE_SELF, &mut usage) };
            eprintln!(
                "PHASE cpu_user {}.{:06}",
                usage.ru_utime.tv_sec, usage.ru_utime.tv_usec
            );
            eprintln!(
                "PHASE cpu_system {}.{:06}",
                usage.ru_stime.tv_sec, usage.ru_stime.tv_usec
            );
            eprintln!("PHASE max_rss {}", usage.ru_maxrss);
        }
    }
}
