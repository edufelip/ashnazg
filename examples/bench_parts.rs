//! Measurement only: XZ decode and SHA-256 speed, alone. Usage: bench_parts ARCHIVE
use sha2::{Digest, Sha256};
use std::{fs::File, io::Read, time::Instant};
use xz2::{
    read::XzDecoder,
    stream::{CONCATENATED, Stream},
};

fn main() -> anyhow::Result<()> {
    let path = std::env::args().nth(1).unwrap();
    let mut buffer = vec![0u8; 65536];
    let began = Instant::now();
    let stream = Stream::new_stream_decoder(128 << 20, CONCATENATED)?;
    let mut decoder = XzDecoder::new_stream(File::open(&path)?, stream);
    let mut total = 0u64;
    loop {
        let count = decoder.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        total += count as u64;
    }
    eprintln!(
        "PHASE decode_only {:.4}\nPHASE decoded_bytes {total}",
        began.elapsed().as_secs_f64()
    );
    let began = Instant::now();
    let mut hasher = Sha256::new();
    for _ in 0..16384 {
        hasher.update(&buffer);
    }
    std::hint::black_box(hasher.finalize());
    eprintln!(
        "PHASE sha256_gib_per_s {:.3}",
        1.0 / began.elapsed().as_secs_f64()
    );
    Ok(())
}
