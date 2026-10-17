#include "testing.h"
#include "server-task.h"
#include "chat-peg-parser.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

static void test_raw_completion(testing & t) {
    for (auto type : {TASK_RESPONSE_TYPE_NONE, TASK_RESPONSE_TYPE_OAI_CMPL}) {
        task_result_state state{common_chat_parser_params{}};
        std::string content;
        for (const std::string & chunk : {std::string("Hello "), std::string("world"), std::string("!")}) {
            server_task_result_cmpl_partial partial{};
            partial.res_type = type;
            partial.content = chunk;
            partial.tokens = {123};
            partial.n_decoded = 1;
            partial.update(state);
            const auto output = partial.to_json();
            content += type == TASK_RESPONSE_TYPE_NONE
                ? output.at("content").get<std::string>()
                : output.at("choices").at(0).at("text").get<std::string>();
            t.assert_true(partial.is_updated);
            t.assert_true(partial.oaicompat_msg_diffs.empty());
            t.assert_true(state.generated_text.empty());
            t.assert_true(state.chat_msg.empty());
        }
        t.assert_true(content == "Hello world!");
        for (bool stream : {false, true}) {
            server_task_result_cmpl_final final{};
            final.res_type = type;
            final.stream = stream;
            final.content = stream ? "" : content;
            final.stop = STOP_TYPE_LIMIT;
            final.update(state);
            const auto output = final.to_json();
            const auto result = type == TASK_RESPONSE_TYPE_NONE
                ? output.at("content").get<std::string>()
                : output.at("choices").at(0).at("text").get<std::string>();
            t.assert_true(result == final.content);
            t.assert_true(final.is_updated);
            t.assert_true(state.generated_text.empty());
            t.assert_true(final.oaicompat_msg.empty());
        }
    }
}

static void test_chat_and_transcription(testing & t) {
    for (auto type : {TASK_RESPONSE_TYPE_OAI_CHAT, TASK_RESPONSE_TYPE_OAI_RESP, TASK_RESPONSE_TYPE_ANTHROPIC, TASK_RESPONSE_TYPE_OAI_ASR}) {
        task_result_state state{common_chat_parser_params{}};
        std::string content;
        for (const std::string & chunk : {std::string("Hello "), std::string("world!")}) {
            server_task_result_cmpl_partial partial{};
            partial.res_type = type;
            partial.content = chunk;
            partial.n_decoded = 1;
            partial.update(state);
            content += chunk;
            t.assert_true(state.generated_text == content);
            t.assert_true(state.chat_msg.content == content);
            t.assert_true(partial.oaicompat_msg_diffs.size() == 1);
            t.assert_true(partial.oaicompat_msg_diffs.at(0).content_delta == chunk);
        }
        server_task_result_cmpl_final final{};
        final.res_type = type;
        final.stream = true;
        final.stop = STOP_TYPE_EOS;
        final.update(state);
        t.assert_true(final.oaicompat_msg.content == content);
        t.assert_true(final.oaicompat_msg_diffs.empty());
        if (type == TASK_RESPONSE_TYPE_OAI_ASR) {
            t.assert_true(final.to_json().at("text") == content);
        }
    }
}

static void test_reasoning_and_prefill(testing & t) {
    common_chat_parser_params params;
    params.parser = build_chat_peg_parser([](common_chat_peg_builder & p) {
        return p.literal("<think>") + p.reasoning(p.until("</think>")) + "</think>" + p.content(p.rest()) + p.end();
    });
    params.generation_prompt = "<think>consider</think>Hello ";
    params.is_continuation = true;
    task_result_state state{params};
    server_task_result_cmpl_partial partial{};
    partial.res_type = TASK_RESPONSE_TYPE_OAI_CHAT;
    partial.content = "world!";
    partial.update(state);
    t.assert_true(state.chat_msg.reasoning_content == "consider");
    t.assert_true(state.chat_msg.content == "Hello world!");
    t.assert_true(partial.oaicompat_msg_diffs.size() == 1);
    t.assert_true(partial.oaicompat_msg_diffs.at(0).content_delta == "world!");
    t.assert_true(partial.oaicompat_msg_diffs.at(0).reasoning_content_delta.empty());
}

static void test_begin_marker(testing & t) {
    task_result_state state{common_chat_parser_params{}};
    server_task_result_cmpl_partial partial{};
    partial.res_type = TASK_RESPONSE_TYPE_OAI_CHAT;
    partial.is_begin = true;
    partial.content = "ignored";
    partial.update(state);
    t.assert_true(partial.to_json().is_null());
    t.assert_true(state.generated_text.empty());
}

static int bench_update(int chunks) {
    if (chunks <= 0) {
        std::fprintf(stderr, "benchmark chunks must be positive\n");
        return 1;
    }
    const std::string chunk(32, 'a');
    for (auto type : {TASK_RESPONSE_TYPE_NONE, TASK_RESPONSE_TYPE_OAI_CMPL}) {
        std::vector<double> samples;
        size_t retained = 0;
        for (int repeat = 0; repeat < 3; ++repeat) {
            task_result_state state{common_chat_parser_params{}};
            server_task_result_cmpl_partial partial{};
            partial.res_type = type;
            partial.content = chunk;
            const auto start = std::chrono::steady_clock::now();
            for (int i = 0; i < chunks; ++i) {
                partial.oaicompat_msg_diffs.clear();
                partial.update(state);
            }
            const auto end = std::chrono::steady_clock::now();
            samples.push_back(std::chrono::duration<double, std::micro>(end - start).count() / chunks);
            retained = state.generated_text.size() + state.chat_msg.content.size();
        }
        std::sort(samples.begin(), samples.end());
        std::printf("task_update response_type=%d chunks=%d chunk_bytes=%zu retained_bytes=%zu median_us=%.3f min_us=%.3f max_us=%.3f\n", int(type), chunks, chunk.size(), retained, samples[1], samples.front(), samples.back());
    }
    return 0;
}

int main(int argc, char ** argv) {
    if (argc > 1 && std::string(argv[1]) == "--bench") {
        return bench_update(argc > 2 ? std::atoi(argv[2]) : 4096);
    }
    testing t;
    if (argc > 1) {
        t.set_filter(argv[1]);
    }
    t.test("raw_completion", test_raw_completion);
    t.test("chat_and_transcription", test_chat_and_transcription);
    t.test("reasoning_and_prefill", test_reasoning_and_prefill);
    t.test("begin_marker", test_begin_marker);
    return t.summary();
}
