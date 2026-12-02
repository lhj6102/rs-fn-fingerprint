# Measuring process-per-artifact fingerprints

From this checkout on Linux (Python 3.9+, GNU time), with the real review `.artf`
files **materialized** in the corpus and no concurrent builds or other benchmarks:

```sh
cargo build --release --locked  # build each revision with the same toolchain
python3 bench/corpus.py /path/to/lostbuilds-rs /absolute/path/to/binary
python3 bench/corpus.py /path/to/lostbuilds-rs /absolute/path/to/old --compare /absolute/path/to/new
```

No shell evaluation or repository writes. Calls keep their original argv and
artifact cwd. Distinct means identical argv **and** resolved input paths. The
representative is the median Rust size among distinct skill-item commands; the
largest uses the largest Rust source across all commands. We time 50 fresh
processes per case (one untimed warmup; nearest-rank p95). Both corpus runs use
the same shuffle, one fresh process and private temp directory per command, and
bounded concurrency (`--jobs`, default available CPUs like Artifactize; set
explicitly under a CPU quota). Wall includes scheduling, directory setup/cleanup
and stdout/stderr collection. CPU is summed child user+system time. A separate
GNU time pass measures maximum individual RSS, not aggregate parallel RSS.
Comparison checks status, stdout and stderr byte-for-byte in **every** cwd,
including duplicate commands. The manifest hash identifies the exact call list;
source files must also stay unchanged between runs.

## Baseline

Release `8cdd2ad`, rustc 1.99.1, Intel Core Ultra 7 270K Plus, Linux/WSL2,
24 available CPUs. Corpus `f905df33` plus generated reviews: 17,110 calls,
1,326 different argv, 1,420 distinct with resolved paths. Manifest SHA-256
`72db16820d6c2da5b4baa4a40f01acfb12734140042504a13665ac72024f5238`.

| Metric | Baseline |
|---|---:|
| Representative (`artist.rs`, 103,958 B, `s31930`), mean / p95 | 7.723 / 8.229 ms |
| Largest (`demonic.rs`, 214,937 B, `s27030`), mean / p95 | 10.384 / 10.898 ms |
| Serial corpus wall / CPU | 9.213 / 8.666 s |
| 24 jobs corpus wall / CPU | 0.798 / 10.765 s |
| Peak RSS, representative / largest / corpus max | 11,592 / 11,888 / 18,108 KiB |
