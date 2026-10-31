#include "ggml.h"
#include "llama.h"

#include <algorithm>
#include <cstdio>
#include <vector>

static void bench_penalties() {
    const int n_iter = 256;
    for (const int n_vocab : {32768, 131072, 151936}) {
        for (const int n_candidates : {40, n_vocab}) {
            for (const int n_history : {64, 512}) {
                std::vector<llama_token_data> data;
                for (int i = 0; i < n_candidates; ++i) {
                    data.push_back({i, float(i % 31 - 15) / 7.0f, 0.0f});
                }
                auto cur = data;
                auto * sampler = llama_sampler_init_penalties(n_vocab, n_history, 1.1f, 0.2f, 0.3f);
                for (int i = 0; i < n_history; ++i) {
                    llama_sampler_accept(sampler, (i * 173) % n_vocab);
                }
                for (int i = 0; i < 8; ++i) {
                    std::copy(data.begin(), data.end(), cur.begin());
                    llama_token_data_array cur_p = {cur.data(), cur.size(), -1, false};
                    llama_sampler_apply(sampler, &cur_p);
                }
                double checksum = 0.0;
                const int64_t t_start = ggml_time_us();
                for (int i = 0; i < n_iter; ++i) {
                    std::copy(data.begin(), data.end(), cur.begin());
                    llama_token_data_array cur_p = {cur.data(), cur.size(), -1, false};
                    llama_sampler_apply(sampler, &cur_p);
                    checksum += cur[0].logit;
                }
                const int64_t t_end = ggml_time_us();
                llama_sampler_free(sampler);
                printf("penalties: n_vocab=%d candidates=%d history=%d: %.3f us/iter checksum=%.6f\n",
                        n_vocab, n_candidates, n_history, (t_end - t_start) / (double) n_iter, checksum);
            }
        }
    }
}

int main() {
    ggml_time_init();
    bench_penalties();
    return 0;
}
