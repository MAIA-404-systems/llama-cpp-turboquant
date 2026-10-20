"""Run with python -m unittest discover -s tools/server/tests -p test_bench_paired.py."""

import copy
import hashlib
import importlib.util
import io
import json
import pathlib
import unittest
from unittest import mock


SPEC = importlib.util.spec_from_file_location("bench_paired", pathlib.Path(__file__).with_name("bench-paired.py"))
BENCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BENCH)
PLOT_SPEC = importlib.util.spec_from_file_location("plot_paired", pathlib.Path(__file__).with_name("plot-paired.py"))
PLOT = importlib.util.module_from_spec(PLOT_SPEC)
PLOT_SPEC.loader.exec_module(PLOT)


class EventResponse(io.BytesIO):
    def __init__(self, events):
        lines = [b": keep-alive\n\n"]
        lines.extend(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)
        lines.append(b"data: [DONE]\n\n")
        super().__init__(b"".join(lines))
        self.headers = {"Content-Type": "text/event-stream; charset=utf-8"}


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.plan = {
            "settings": {"tokens": 4},
            "prompts": [
                {"token_ids": [1, 10], "tokens_sha256": "prompt-zero"},
                {"token_ids": [1, 20], "tokens_sha256": "prompt-one"},
            ],
        }
        self.case = {"id": "c2", "concurrency": 2}
        self.events = [
            None,
            {"index": 1, "content": "second", "tokens": [202, 203]},
            {"index": 0, "content": "first", "tokens": [102]},
            None,
            {"index": 0, "content": " answer", "tokens": [103, 104]},
            {"index": 1, "content": " answer", "tokens": [204]},
            {"index": 1, "stop": True, "tokens_predicted": 4},
            {"index": 0, "stop": True, "tokens_predicted": 4},
        ]

    def measure(self, events):
        with mock.patch.object(BENCH.urllib.request, "urlopen", return_value=EventResponse(events)) as opened:
            result = BENCH.measure_batch("http://127.0.0.1:12345", self.case, self.plan, 5)
        payload = json.loads(opened.call_args.args[0].data)
        self.assertEqual(payload["prompt"], [[1, 10], [1, 20]])
        self.assertTrue(payload["return_tokens"])
        self.assertFalse(payload["cache_prompt"])
        return result

    def test_null_and_interleaved_native_events_preserve_each_completion(self):
        batch = self.measure(self.events)
        self.assertTrue(batch["valid"])
        self.assertEqual(batch["total_tokens"], 8)
        self.assertEqual([item["index"] for item in batch["requests"]], [0, 1])
        for item, text, tokens in zip(batch["requests"], (b"first answer", b"second answer"), (b"[102,103,104]", b"[202,203,204]")):
            self.assertEqual(item["content_sha256"], hashlib.sha256(text).hexdigest())
            self.assertEqual(item["streamed_tokens_sha256"], hashlib.sha256(tokens).hexdigest())
            self.assertEqual(item["streamed_token_ids"], 3)
            self.assertEqual(item["tokens"], 4)
            self.assertGreaterEqual(item["latency_ms"], item["ttft_ms"])
        self.assertAlmostEqual(batch["tokens_per_second"] * batch["elapsed_seconds"], 8)

    def test_count_mismatch_or_truncation_invalidates_measurement(self):
        for final_change in ({"tokens_predicted": 3}, {"truncated": True}):
            with self.subTest(final_change=final_change):
                events = copy.deepcopy(self.events)
                events[-1].update(final_change)
                self.assertFalse(self.measure(events)["valid"])

    def test_missing_final_result_is_not_a_successful_batch(self):
        with self.assertRaisesRegex(RuntimeError, "completion 0 ended"):
            self.measure(self.events[:-1])

    def test_invalid_index_and_events_after_final_are_rejected(self):
        for event, error in (({"index": 2}, "invalid completion index"), ({"index": 0}, "after completion 0")):
            with self.subTest(event=event), self.assertRaisesRegex(RuntimeError, error):
                self.measure(self.events + [event])


def comparison_fixture():
    plan = {
        "settings": {"seed": 271828, "stage": "confirmation"},
        "cases": [{"id": "c1", "concurrency": 1}],
        "pairs": [{"id": index, "order": ["baseline", "candidate"] if index % 2 == 0 else ["candidate", "baseline"]} for index in range(12)],
    }
    runs = []
    for pair in plan["pairs"]:
        for version, speed in (("baseline", 20.0), ("candidate", 24.0)):
            request = {"index": 0, "tokens": 64, "content_sha256": "same-content", "streamed_tokens_sha256": "same-tokens", "ttft_ms": 100.0, "latency_ms": 3300.0}
            batch = {"case_id": "c1", "requests": [request], "valid": True, "tokens_per_second": speed, "mean_ttft_ms": 100.0, "mean_decode_ms": 3200.0, "mean_latency_ms": 3300.0}
            runs.append({"pair_id": pair["id"], "version": version, "completed": True, "batches": [batch]})
    return plan, runs


class EvidenceTests(unittest.TestCase):
    def test_observer_pause_keeps_results_but_blocks_confirmation(self):
        plan, runs = comparison_fixture()
        runs[0]["batches"][0]["memory_samples"] = [
            {"elapsed_seconds": elapsed, "working_set_bytes": 100, "private_commit_bytes": 200}
            for elapsed in (0, 0.1, 1780, 1780.1)
        ]
        row, = BENCH.summarize(plan, runs)
        self.assertEqual(row["pairs"], 12)
        self.assertAlmostEqual(row["maximum_sampling_gap_seconds"], 1779.9)
        self.assertFalse(row["timing_observation_continuous"])
        self.assertFalse(row["confirmation_eligible"])
        self.assertFalse(row["throughput_improvement_supported"])

    def test_exact_sign_test_and_multiple_comparison_correction(self):
        result = BENCH.sign_test([1.2] * 12, 2)
        self.assertEqual(result["one_sided_p_value"], 1 / 4096)
        self.assertEqual(result["bonferroni_p_value"], 2 / 4096)
        result = BENCH.sign_test([1.2] * 6 + [0.8] * 6, 1)
        self.assertEqual(result["one_sided_p_value"], 2510 / 4096)
        self.assertEqual(BENCH.sign_test([1.0] * 12, 2)["one_sided_p_value"], 1)

    def test_complete_matching_balanced_evidence_can_confirm_a_gain(self):
        row, = BENCH.summarize(*comparison_fixture())
        self.assertTrue(row["confirmation_eligible"])
        self.assertTrue(row["throughput_improvement_supported"])
        self.assertTrue(row["throughput_gain_at_least_five_percent_supported"])
        self.assertEqual(row["order_strata"]["baseline_first"]["pairs"], 6)
        self.assertEqual(row["order_strata"]["candidate_first"]["pairs"], 6)

    def test_partial_server_run_cannot_confirm_even_with_all_batches(self):
        plan, runs = comparison_fixture()
        runs[-1]["completed"] = False
        row, = BENCH.summarize(plan, runs)
        self.assertTrue(row["all_planned_pairs_present"])
        self.assertFalse(row["all_server_runs_completed"])
        self.assertFalse(row["confirmation_eligible"])
        self.assertFalse(row["throughput_improvement_supported"])

    def test_missing_planned_pair_cannot_confirm_a_favorable_subset(self):
        plan, runs = comparison_fixture()
        row, = BENCH.summarize(plan, runs[:-1])
        self.assertEqual(row["pairs"], 11)
        self.assertFalse(row["all_planned_pairs_present"])
        self.assertFalse(row["confirmation_eligible"])
        self.assertFalse(row["throughput_improvement_supported"])

    def test_equal_text_with_different_token_ids_cannot_confirm(self):
        plan, runs = comparison_fixture()
        for run in runs:
            if run["version"] == "candidate":
                run["batches"][0]["requests"][0]["streamed_tokens_sha256"] = "different-tokens"
        row, = BENCH.summarize(plan, runs)
        self.assertTrue(row["outputs_stable_within_each_version"])
        self.assertFalse(row["paired_outputs_equal"])
        self.assertFalse(row["confirmation_eligible"])
        self.assertFalse(row["throughput_improvement_supported"])

    def test_duplicate_run_cannot_select_the_more_favorable_result(self):
        plan, runs = comparison_fixture()
        with self.assertRaisesRegex(ValueError, "duplicate run"):
            BENCH.summarize(plan, runs + [copy.deepcopy(runs[0])])


class ReportTests(unittest.TestCase):
    def test_report_applies_family_correction(self):
        row, = BENCH.summarize(*comparison_fixture())
        self.assertTrue(row["throughput_improvement_supported"])
        self.assertEqual(PLOT.status(row, "confirmation", 0.14)[0], "Gain non etabli")
        self.assertEqual(PLOT.status(row, "confirmation", 0.0017)[0], "Critere de gain satisfait")

    def test_recovered_series_remains_descriptive(self):
        row, = BENCH.summarize(*comparison_fixture())
        row["analysis_status"] = "descriptive_only_after_interruption"
        self.assertEqual(PLOT.status(row, "confirmation", 0.0017)[0], "REPRISE: DESCRIPTIF UNIQUEMENT")

    def test_report_rejects_incomplete_server_run(self):
        row, = BENCH.summarize(*comparison_fixture())
        row["all_server_runs_completed"] = False
        self.assertEqual(PLOT.status(row, "confirmation", 0.0017)[0], "EXPERIENCE INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
