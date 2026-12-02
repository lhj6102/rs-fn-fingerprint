# Measuring process-per-artifact fingerprints

From this checkout on Linux (Python 3.9+, GNU time), with the real review `.artf`
files **materialized** in the corpus and no concurrent builds or other benchmarks:

```sh
corpus=/path/to/lostbuilds-rs
base=$(mktemp -d)
git archive 947fcdd | tar -x -C "$base"
cargo build --release --locked --manifest-path "$base/Cargo.toml" --target-dir "$base/build"
cargo build --release --locked --target-dir target
old="$base/build/release/rs-fn-fingerprint"; new=target/release/rs-fn-fingerprint
python3 bench/corpus.py "$corpus" "$old"
python3 bench/corpus.py "$corpus" "$new"
python3 bench/corpus.py "$corpus" "$old" --compare "$new"
```

The benchmark never evaluates a shell command or writes in the corpus. Calls keep their original argv and
artifact cwd. Distinct means identical argv **and** resolved input paths. The
representative is the median Rust size among distinct skill-item commands; the
largest uses the largest Rust source across all commands. We time 50 fresh
processes per case (one untimed warmup; nearest-rank p95). Both corpus runs use
the same shuffle, one fresh process and private temp directory per command, and
bounded concurrency (`--jobs`, default available CPUs like Artifactize; set
explicitly under a CPU quota). Corpus wall time includes scheduling, directory setup/cleanup
and stdout/stderr collection. CPU is summed child user+system time. A separate
GNU time pass measures maximum individual RSS, not aggregate parallel RSS.
Comparison checks status, stdout and stderr byte-for-byte in **every** cwd,
including duplicate commands. It then tests edits to temporary copies of a Rust
function, a JSON item and a TOML table, and checks the 1.2× RSS ceiling per
distinct command. The manifest hash identifies the exact call list;
source files must also stay unchanged between runs.

## Results

Release `947fcdd`, rustc 1.99.1, Intel Core Ultra 7 270K Plus, Linux/WSL2,
24 available CPUs. Corpus `f905df33` plus generated reviews: 17,110 calls,
1,326 different argv, 1,420 distinct with resolved paths. Manifest SHA-256
`72db16820d6c2da5b4baa4a40f01acfb12734140042504a13665ac72024f5238`.

| Metric | Baseline | Optimized |
|---|---:|---:|
| Representative (`artist.rs`, 103,958 B, `s31930`), mean / p95 | 7.723 / 8.229 ms | 5.084 / 5.427 ms |
| Largest (`demonic.rs`, 214,937 B, `s27030`), mean / p95 | 10.384 / 10.898 ms | 8.044 / 8.542 ms |
| Serial corpus wall / CPU | 9.213 / 8.666 s | 6.011 / 5.659 s |
| 24 jobs corpus wall / CPU | 0.798 / 10.765 s | 0.711 / 6.404 s |
| Peak RSS, representative / largest / corpus max | 11,592 / 11,888 / 18,108 KiB | 8,968 / 10,284 / 11,388 KiB |

Worst paired RSS ratio: **1.000×** across 1,420 commands. No mismatches in
17,110 real cwd comparisons. All three edits changed the digest and the two
binaries agreed after each. The original test suite was also replayed with its
CLI calls and in-memory Rust/JSON/TOML query inputs sent through both releases
(360 exact status/stdout/stderr comparisons, including errors and fixtures).

The CLI still parses the entire input. Rust renders tokens and visits references
only when needed; item-only JSON borrows strings and keys, and literal paths
skip the recursive path inventory. Thin LTO is enabled for release builds.
Nothing is persisted between invocations. These are warm-filesystem measurements
of the fingerprint commands, not an end-to-end Artifactize status benchmark.
