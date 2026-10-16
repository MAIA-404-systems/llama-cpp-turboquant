#include "testing.h"
#include "server-stream.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <string>
#include <thread>
#include <vector>

static constexpr size_t stream_cap = 4 * 1024 * 1024;

struct stream_fixture {
    const std::function<bool()> never_stop = [] { return false; };
    server_http_req req = {{}, {}, {}, {}, {}, {}, never_stop};
    std::unique_ptr<server_res_spipe> producer;
    std::string pending;

    explicit stream_fixture(const std::string & id) {
        req.headers["X-Conversation-Id"] = id;
        req.params["conv_id"] = id;
        producer = std::make_unique<server_res_spipe>();
        producer->set_req(&req);
        producer->set_next([this](std::string & output) {
            output = pending;
            return true;
        });
    }

    ~stream_fixture() {
        producer.reset();
        server_stream_make_delete_handler()(req);
    }

    void append(const std::string & data) {
        pending = data;
        std::string output;
        producer->next(output);
    }

    void finish() {
        producer.reset();
    }

    std::pair<int, std::string> replay(size_t offset) {
        server_http_req get_req = {{}, {}, {}, {}, {}, {}, never_stop};
        get_req.params = req.params;
        get_req.params["from"] = std::to_string(offset);
        auto response = server_stream_make_get_handler()(get_req);
        std::string result;
        if (response->next) {
            std::string chunk;
            while (response->next(chunk)) {
                result += chunk;
                chunk.clear();
            }
        }
        return {response->status, std::move(result)};
    }
};

static std::string pattern(size_t size, size_t start = 0) {
    std::string data(size, '\0');
    for (size_t i = 0; i < size; ++i) {
        data[i] = static_cast<char>((start + i) % 251);
    }
    return data;
}

static void test_replay(testing & t) {
    stream_fixture stream("test-stream-small");
    stream.append("first");
    stream.append("");
    stream.append("next");
    stream.finish();
    t.assert_true(stream.replay(0) == std::make_pair(200, std::string("firstnext")));
    t.assert_true(stream.replay(5) == std::make_pair(200, std::string("next")));
    t.assert_true(stream.replay(9) == std::make_pair(200, std::string()));
}

static void test_wrapped_replay(testing & t) {
    stream_fixture stream("test-stream-wrap");
    std::string data = pattern(stream_cap - 53);
    stream.append(data);
    for (size_t n : {size_t(127), size_t(329), stream_cap / 2, stream_cap / 2 + 17}) {
        auto chunk = pattern(n, data.size());
        stream.append(chunk);
        data += chunk;
    }
    stream.finish();
    const size_t prefix = data.size() - stream_cap;
    t.assert_true(stream.replay(prefix - 1).first == 400);
    t.assert_true(stream.replay(prefix) == std::make_pair(200, data.substr(prefix)));
    t.assert_true(stream.replay(prefix + 113) == std::make_pair(200, data.substr(prefix + 113)));
    t.assert_true(stream.replay(data.size() - 7) == std::make_pair(200, data.substr(data.size() - 7)));
}

static void test_oversize_chunk(testing & t) {
    stream_fixture stream("test-stream-oversize");
    stream.append("old");
    std::string data = pattern(stream_cap + 777);
    stream.append(data);
    stream.append("after");
    data += "after";
    stream.finish();
    const size_t prefix = 3 + data.size() - stream_cap;
    t.assert_true(stream.replay(prefix - 1).first == 400);
    t.assert_true(stream.replay(prefix) == std::make_pair(200, data.substr(data.size() - stream_cap)));
}

static void test_replace_and_cancel(testing & t) {
    stream_fixture first("test-stream-replace");
    first.append("old");
    t.assert_true(!first.producer->should_stop());
    stream_fixture second("test-stream-replace");
    t.assert_true(first.producer->should_stop());
    second.append("new");
    second.finish();
    t.assert_true(second.replay(0) == std::make_pair(200, std::string("new")));
    server_stream_make_delete_handler()(first.req);
    t.assert_true(first.replay(0).first == 404);
}

static void test_concurrent_read(testing & t) {
    stream_fixture stream("test-stream-concurrent");
    const std::string initial = pattern(stream_cap - 53);
    stream.append(initial);
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    const std::function<bool()> should_stop = [&] { return std::chrono::steady_clock::now() >= deadline; };
    server_http_req get_req = {{}, {}, {}, {}, {}, {}, should_stop};
    get_req.params = stream.req.params;
    get_req.params["from"] = std::to_string(initial.size());
    auto response = server_stream_make_get_handler()(get_req);
    const std::string expected = pattern(1024 * 256);
    std::thread producer([&] {
        for (size_t i = 0; i < expected.size(); i += 1024) {
            stream.append(expected.substr(i, 1024));
            std::this_thread::yield();
        }
        stream.finish();
    });
    std::string result;
    std::string chunk;
    while (response->next(chunk)) {
        result += chunk;
        chunk.clear();
    }
    producer.join();
    t.assert_true(result == expected);
    t.assert_true(stream.replay(initial.size()) == std::make_pair(200, expected));
}

static int bench_append(int iterations) {
    if (iterations <= 0) {
        std::fprintf(stderr, "benchmark iterations must be positive\n");
        return 1;
    }
    const std::string initial(stream_cap, 'i');
    const std::string chunk(1024, 'a');
    for (int count : {1, 8}) {
        std::vector<std::unique_ptr<stream_fixture>> streams;
        for (int i = 0; i < count; ++i) {
            streams.emplace_back(std::make_unique<stream_fixture>("bench-stream-" + std::to_string(i)));
            streams.back()->append(initial);
        }
        std::vector<double> samples;
        for (int repeat = 0; repeat < 3; ++repeat) {
            const auto start = std::chrono::steady_clock::now();
            for (int i = 0; i < iterations; ++i) {
                for (auto & stream : streams) {
                    stream->append(chunk);
                }
            }
            const auto end = std::chrono::steady_clock::now();
            samples.push_back(std::chrono::duration<double, std::micro>(end - start).count() / (iterations * count));
        }
        std::sort(samples.begin(), samples.end());
        std::printf("stream_append sessions=%d retained_bytes=%zu chunk_bytes=%zu iterations=%d median_us=%.3f min_us=%.3f max_us=%.3f\n", count, stream_cap, chunk.size(), iterations, samples[1], samples.front(), samples.back());
    }
    return 0;
}

int main(int argc, char ** argv) {
    if (argc > 1 && std::string(argv[1]) == "--bench") {
        return bench_append(argc > 2 ? std::atoi(argv[2]) : 2000);
    }
    testing t;
    if (argc > 1) {
        t.set_filter(argv[1]);
    }
    t.test("replay", test_replay);
    t.test("wrapped_replay", test_wrapped_replay);
    t.test("oversize_chunk", test_oversize_chunk);
    t.test("replace_and_cancel", test_replace_and_cancel);
    t.test("concurrent_read", test_concurrent_read);
    server_stream_session_manager_stop();
    return t.summary();
}
