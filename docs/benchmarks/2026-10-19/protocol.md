# Confirmation protocol, fixed before execution

Local CPU: Intel Core Ultra 7 155U, Windows, 16 GiB installed RAM. The user closed heavy applications before this series. Codex remains open. Builds and inference are sequential. No speed result is assumed in advance.

Four experiments are fixed in `run-confirmation.ps1`:

| Experiment | Comparison | Pairs | Sessions | Generated tokens per request |
| --- | --- | ---: | --- | ---: |
| qwen-standard | Previous server vs final server, same settings | 12 | 1, 4 | 64 |
| qwen-editing | Final server vs same executable with existing ngram-simple option | 12 | 1 | 256 |
| phi-standard | Previous server vs final server, same settings | 8 | 1, 4 | 64 |
| qwen-ngram-control | Final server vs same executable with ngram-simple on ordinary prompts | 8 | 1, 4 | 64 |

The previous server is frozen from codex/upgrades (source 11d953afe, version string da16785dc). The candidate contains persistent CPU pools and conditional speculative sampler snapshots. Both use MSVC Release, AVX2, OpenMP, eight generation and batch threads. No GPU offload or quantization change is included. The models are Qwen2.5 1.5B Instruct Q4_K_M and Phi3.5 Mini Instruct Q4_K_M. Each immutable JSON plan captures executable/model hashes, arguments, prompts, token IDs, environment and randomized balanced AB/BA order.

Each side starts a fresh process. Every case has one excluded warmup followed by one measured batch. Identical token prompts arrive in one native completion HTTP request. Prompt caching is disabled, sampling is greedy, EOS is ignored, the requested output length is fixed. These are raw completion workloads, not chat-template or stochastic arrival benchmarks. Timing includes prefill and streamed generation but excludes startup. The editing task changes a tax constant in a supplied Python module; ngram-simple is an existing prompt-copy draft mechanism, not a new algorithm introduced by this branch.

Primary measurement is aggregate end-to-end tokens/s. Report all paired ratios, geometric mean, bootstrap interval (10,000 fixed-seed resamples), exact one-sided sign test, both order strata, TTFT and sampled private memory. The harness corrects throughput tests across session counts inside each experiment. Also report sign-test p-values corrected across all seven declared endpoints; do not treat a favorable subset as a universal speedup. Quantile and memory summaries are descriptive, without confidence intervals.

No early stopping or extension based on significance. All measured pairs are retained, including regressions. No exploratory pilot enters confirmation. Identical output hashes, stable outputs within versions, complete pairs, expected token counts and no truncation are required for a confirmed equivalent-work speedup. A Windows observer gap above five seconds blocks confirmation without deleting the sample. Temporary automatic-sleep inhibition is scoped to each benchmark process; manual sleep and unrelated workloads remain outside its control. A failed or interrupted run is preserved and disclosed, not silently replaced.

Practical significance is separate from statistical significance: a 5% improvement is the declared useful threshold. The report must distinguish gains due to source changes from gains due to enabling an existing runtime option. A result on this laptop does not establish NVIDIA, AMD or other Intel GPU performance, other model families, recurrent checkpoint paths, or all production traffic patterns.
