#include "testing.h"
#include "server-queue.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <future>
#include <memory>
#include <thread>

struct queue_result : server_task_result {
    int value;
    std::shared_ptr<int> lifetime;

    queue_result(int task, int value, std::shared_ptr<int> lifetime = {}) : value(value), lifetime(std::move(lifetime)) {
        id = task;
    }

    json to_json() override { return value; }
    server_task_result * clone() const override { return new queue_result(*this); }
};

static server_task_result_ptr result(int task, int value, std::shared_ptr<int> lifetime = {}) {
    return std::make_unique<queue_result>(task, value, std::move(lifetime));
}

static int value(const server_task_result_ptr & item) {
    return item ? static_cast<queue_result *>(item.get())->value : -1;
}

static void test_order(testing & t) {
    server_response responses;
    responses.add_waiting_task_ids({1, 2});
    responses.add_waiting_task_id(3);
    responses.send(result(3, 30));
    responses.send(result(2, 20));
    responses.send(result(1, 10));
    responses.send(result(2, 21));
    t.assert_true(value(responses.recv_with_timeout({1}, 0)) == 10);
    t.assert_true(value(responses.recv_with_timeout({1, 2, 3}, 0)) == 30);
    t.assert_true(value(responses.recv_with_timeout({1, 2}, 0)) == 20);
    t.assert_true(value(responses.recv_with_timeout({2}, 0)) == 21);
    t.assert_true(!responses.recv_with_timeout({1, 2, 3}, 0));
}

static void test_cleanup(testing & t) {
    server_response responses;
    responses.add_waiting_task_ids({1, 2, 3});
    auto lifetime = std::make_shared<int>(1);
    std::weak_ptr<int> weak = lifetime;
    responses.send(result(1, 10, lifetime));
    responses.send(result(2, 20, lifetime));
    lifetime.reset();
    responses.send(result(3, 30));
    responses.remove_waiting_task_ids({1, 2});
    t.assert_true(weak.expired());
    responses.send(result(1, 11));
    responses.add_waiting_task_id(1);
    t.assert_true(!responses.recv_with_timeout({1, 2}, 0));
    t.assert_true(value(responses.recv_with_timeout({3}, 0)) == 30);
    responses.send(result(1, 12));
    t.assert_true(value(responses.recv_with_timeout({1}, 0)) == 12);
    responses.send(result(1, 13));
    responses.remove_waiting_task_id(1);
    responses.add_waiting_task_id(1);
    t.assert_true(!responses.recv_with_timeout({1}, 0));
}

static void test_blocking(testing & t) {
    server_response responses;
    responses.add_waiting_task_ids({1, 2});
    responses.send(result(2, 20));
    auto reader = std::async(std::launch::async, [&] { return responses.recv(1); });
    t.assert_true(reader.wait_for(std::chrono::milliseconds(50)) == std::future_status::timeout);
    responses.send(result(1, 10));
    t.assert_true(value(reader.get()) == 10);
    t.assert_true(value(responses.recv_with_timeout({2}, 0)) == 20);
}

static void test_broadcast(testing & t) {
    server_response responses;
    responses.add_waiting_task_ids({1, 2, 3});
    responses.remove_waiting_task_id(2);
    responses.broadcast(result(-1, 42));
    auto first = responses.recv_with_timeout({1}, 0);
    auto second = responses.recv_with_timeout({3}, 0);
    t.assert_true(first && first->id == 1 && value(first) == 42);
    t.assert_true(second && second->id == 3 && value(second) == 42);
    t.assert_true(!responses.recv_with_timeout({1, 2, 3}, 0));

    auto waiting = std::async(std::launch::async, [&] { return responses.recv_with_timeout({1, 3}, 5); });
    t.assert_true(waiting.wait_for(std::chrono::milliseconds(50)) == std::future_status::timeout);
    responses.broadcast(result(-1, 43));
    auto received = waiting.get();
    t.assert_true(received && value(received) == 43);
    auto remaining = responses.recv_with_timeout({1, 3}, 0);
    t.assert_true(remaining && received && remaining->id != received->id && value(remaining) == 43);
}

static void test_timeout(testing & t) {
    server_response responses;
    responses.add_waiting_task_ids({1, 2});
    const auto start = std::chrono::steady_clock::now();
    std::thread traffic([&] {
        while (std::chrono::steady_clock::now() - start < std::chrono::milliseconds(1400)) {
            responses.send(result(2, 20));
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
        }
    });
    auto item = responses.recv_with_timeout({1}, 1);
    const auto elapsed = std::chrono::steady_clock::now() - start;
    traffic.join();
    t.assert_true(!item);
    t.assert_true(elapsed >= std::chrono::milliseconds(900));
    t.assert_true(elapsed < std::chrono::milliseconds(2000));
    t.assert_true(value(responses.recv_with_timeout({2}, 0)) == 20);
}

static void test_waiters(testing & t) {
    server_response responses;
    constexpr int clients = 32;
    constexpr int count = 100;
    std::atomic<int> started{0};
    std::vector<std::future<bool>> readers;
    for (int id = 0; id < clients; ++id) {
        responses.add_waiting_task_id(id);
        readers.emplace_back(std::async(std::launch::async, [&, id] {
            ++started;
            for (int n = 0; n < count; ++n) {
                auto item = responses.recv_with_timeout({id}, 5);
                if (!item || item->id != id || value(item) != n) {
                    return false;
                }
            }
            responses.remove_waiting_task_id(id);
            return true;
        }));
    }
    while (started < clients) {
        std::this_thread::yield();
    }
    for (int n = 0; n < count; ++n) {
        for (int id = 0; id < clients; ++id) {
            responses.send(result(id, n));
        }
    }
    for (auto & reader : readers) {
        t.assert_true(reader.get());
    }
}

static void test_shared_waiters(testing & t) {
    server_response responses;
    responses.add_waiting_task_ids({1, 2, 3});
    std::atomic<int> started{0};
    auto receive = [&](std::unordered_set<int> ids) {
        ++started;
        return responses.recv_with_timeout(ids, 5);
    };
    auto first = std::async(std::launch::async, receive, std::unordered_set<int>{1, 2});
    auto second = std::async(std::launch::async, receive, std::unordered_set<int>{2, 3});
    while (started < 2) {
        std::this_thread::yield();
    }
    t.assert_true(first.wait_for(std::chrono::milliseconds(50)) == std::future_status::timeout);
    t.assert_true(second.wait_for(std::chrono::milliseconds(50)) == std::future_status::timeout);
    responses.send(result(2, 20));
    responses.send(result(2, 21));
    auto a = first.get();
    auto b = second.get();
    t.assert_true(a && b && a->id == 2 && b->id == 2);
    t.assert_true(value(a) + value(b) == 41);
    t.assert_true(!responses.recv_with_timeout({1, 2, 3}, 0));
}

static void test_unregister_waiter(testing & t) {
    server_response responses;
    responses.add_waiting_task_id(1);
    std::promise<void> started;
    auto reader = std::async(std::launch::async, [&] {
        started.set_value();
        return responses.recv_with_timeout({1}, 1);
    });
    started.get_future().wait();
    t.assert_true(reader.wait_for(std::chrono::milliseconds(50)) == std::future_status::timeout);
    responses.remove_waiting_task_id(1);
    responses.send(result(1, 10));
    t.assert_true(!reader.get());
    responses.add_waiting_task_id(1);
    responses.send(result(1, 11));
    t.assert_true(value(responses.recv_with_timeout({1}, 0)) == 11);
}

static server_task deferred_task(int id, int id_slot = -1) {
    server_task task(SERVER_TASK_TYPE_COMPLETION);
    task.id = id;
    task.id_slot = id_slot;
    return task;
}

static std::vector<int> drain_tasks(server_queue & queue) {
    std::vector<int> received;
    queue.on_new_task([&](server_task && task) { received.push_back(task.id); });
    queue.on_update_slots([&] { queue.terminate(); });
    queue.start_loop();
    return received;
}

static void test_deferred_ready(testing & t) {
    server_queue queue;
    queue.defer(deferred_task(1, 0));
    queue.defer(deferred_task(2));
    queue.defer(deferred_task(3));
    queue.pop_deferred_task(1, [](const server_task & task) { return task.id_slot != 0; });
    t.assert_true(drain_tasks(queue) == std::vector<int>{2});
    t.assert_true(queue.queue_tasks_deferred_size() == 2);
    queue.pop_deferred_task(-1, [](const server_task &) { return true; });
    t.assert_true(drain_tasks(queue) == std::vector<int>{1});
    queue.pop_deferred_task(-1, [](const server_task &) { return true; });
    t.assert_true(drain_tasks(queue) == std::vector<int>{3});
    t.assert_true(queue.queue_tasks_deferred_size() == 0);
}

static void test_deferred_affinity(testing & t) {
    server_queue queue;
    queue.defer(deferred_task(1));
    queue.defer(deferred_task(2, 1));
    queue.defer(deferred_task(3, 1));
    for (int expected : {2, 3, 1}) {
        queue.pop_deferred_task(1, [](const server_task &) { return true; });
        t.assert_true(drain_tasks(queue) == std::vector<int>{expected});
    }
    t.assert_true(queue.queue_tasks_deferred_size() == 0);
}

static void test_deferred_capacity(testing & t) {
    server_queue queue;
    auto parent = deferred_task(1, 0);
    parent.add_child(1, 10);
    parent.add_child(1, 11);
    queue.defer(std::move(parent));
    queue.defer(deferred_task(2));
    size_t n_free = 0;
    auto can_start = [&](const server_task & task) { return n_free > task.child_tasks.size(); };
    queue.pop_deferred_task(0, can_start);
    t.assert_true(drain_tasks(queue).empty());
    t.assert_true(queue.queue_tasks_deferred_size() == 2);
    n_free = 1;
    queue.pop_deferred_task(0, can_start);
    t.assert_true(drain_tasks(queue) == std::vector<int>{2});
    n_free = 2;
    queue.pop_deferred_task(0, can_start);
    t.assert_true(drain_tasks(queue).empty());
    n_free = 3;
    queue.pop_deferred_task(0, can_start);
    t.assert_true(drain_tasks(queue) == std::vector<int>{1});
    t.assert_true(queue.queue_tasks_deferred_size() == 0);
}

static int bench(int iterations) {
    if (iterations <= 0) {
        return 1;
    }
    for (int clients : {1, 8, 64}) {
        server_response responses;
        for (int id = 0; id < clients; ++id) {
            responses.add_waiting_task_id(id);
            if (id != 0) {
                for (int n = 0; n < 256; ++n) {
                    responses.send(result(id, n));
                }
            }
        }
        std::vector<double> samples;
        for (int repeat = 0; repeat < 3; ++repeat) {
            const auto start = std::chrono::steady_clock::now();
            for (int n = 0; n < iterations; ++n) {
                responses.send(result(0, n));
                if (value(responses.recv_with_timeout({0}, 0)) != n) {
                    return 1;
                }
            }
            samples.push_back(std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - start).count() / iterations);
        }
        std::sort(samples.begin(), samples.end());
        std::printf("response_queue sessions=%d backlog=%d iterations=%d median_us=%.3f min_us=%.3f max_us=%.3f\n", clients, (clients - 1) * 256, iterations, samples[1], samples.front(), samples.back());
    }
    return 0;
}

int main(int argc, char ** argv) {
    ggml_time_init();
    if (argc > 1 && std::string(argv[1]) == "--bench") {
        return bench(argc > 2 ? std::atoi(argv[2]) : 2000);
    }
    testing t;
    if (argc > 1) {
        t.set_filter(argv[1]);
    }
    t.test("order", test_order);
    t.test("cleanup", test_cleanup);
    t.test("blocking", test_blocking);
    t.test("broadcast", test_broadcast);
    t.test("timeout", test_timeout);
    t.test("waiters", test_waiters);
    t.test("shared_waiters", test_shared_waiters);
    t.test("unregister_waiter", test_unregister_waiter);
    t.test("deferred_ready", test_deferred_ready);
    t.test("deferred_affinity", test_deferred_affinity);
    t.test("deferred_capacity", test_deferred_capacity);
    return t.summary();
}
