# Speed campaign, 30 October 2026

Reference source: 9968e9e93, frozen with all adjacent DLLs before edits. Candidate: codex/speed. CPU plus Intel integrated Vulkan, Core Ultra 7 155U. No NVIDIA or AMD measurement is possible on this host.

Code comparisons use equal arguments, model files, pretokenized prompts and output lengths. Four experiments are declared before measurement: Qwen 1.5B CPU default (1 and 4 sessions, 64 tokens), Qwen 1.5B CPU active penalties (1 and 4 sessions, 96 tokens), Qwen 1.5B Vulkan default (1 session, 64 tokens), and Llama 1B draft-simple with the same model as draft (1 session, 64 tokens, depth 3). The last case isolates draft catch-up cost; using the same model as its draft is not a deployment recommendation.

Each experiment has 8 pairs, balanced seeded AB/BA order, fresh server for every side, one warmup per case, no prompt cache, 8 decode and batch threads, 4 slots, total context 4096, f16 KV. Startup and warmup are excluded. All samples and failed attempts are retained. No early stopping, outlier removal or extension of a confirmation series based on its results.

A separate 2-pair exploratory test compares the candidate against itself with batch threads 8 versus 2, four repetitions of the standard prompts, 64 output tokens and 1/4 sessions. If it suggests a useful gain, a new independent 8-pair series will confirm the setting. Regardless of that decision, final inference sign-test correction uses a family of 8 cases (6 code cases plus the 2 possible thread cases). Source gains and configuration gains remain separate.

Primary measure: end-to-end generated tokens/s, including prefill. Paired geometric ratios, per-plan corrected bootstrap intervals, global Bonferroni one-sided sign test, order strata and exact stable output hashes determine the conclusion. At least 5% is the predeclared practical threshold. RAM is observed only to diagnose interference; it is not an optimization target.

The penalties component has a separate fixed 12-pair AB/BA microbenchmark, with identical harness executables loading the old/new DLLs. It is not an inference speed result. Candidate copying is included, existing 8 internal warmups and 256 iterations are unchanged, and all 12 vocabulary/history/candidate-count cases are reported with their own family correction.

Compilation and other benchmarks must not run during a timing series. The user closed heavy applications. Power plan and temperature are not locked; order balance reduces but cannot eliminate their influence. Dense-model tests do not prove recurrent output reordering, and draft checks do not cover every architecture or context shift.
