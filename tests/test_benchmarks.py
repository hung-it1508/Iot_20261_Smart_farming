import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from scripts import verify_n1_n2_n3_benchmarks as bench


class Clock:
    def __init__(self):
        self.now = 0.0

    def perf_counter(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.patch_clock = patch.object(bench.time, 'perf_counter', self.clock.perf_counter)
        self.patch_sleep = patch.object(bench.time, 'sleep', self.clock.sleep)
        self.patch_clock.start()
        self.patch_sleep.start()
        self.addCleanup(self.patch_clock.stop)
        self.addCleanup(self.patch_sleep.stop)

    def test_n1_waits_for_exact_boot_and_sequence(self):
        stale = {'latest_telemetry': {'boot_id': 1, 'seq': 26}}
        current = {'latest_telemetry': {'boot_id': 42, 'seq': 26}}
        with patch.object(bench, 'request_json', side_effect=[stale, current]) as request:
            rows, result = bench.measure_n1(Mock(), Mock(), 'esp32-01', 42, 1, lambda: 130000)
        self.assertEqual(request.call_count, 2)
        self.assertTrue(result['passed'])
        self.assertTrue(rows[0][5])
        self.assertEqual(rows[0][-1], 'SIMULATED')

    def test_stale_n1_summary_times_out_and_fails(self):
        with patch.object(bench, 'request_json', return_value={'latest_telemetry': {'boot_id': 1, 'seq': 26}}):
            rows, result = bench.measure_n1(Mock(), Mock(), 'esp32-01', 42, 1, lambda: 130000)
        self.assertFalse(result['passed'])
        self.assertFalse(rows[0][5])
        self.assertGreaterEqual(rows[0][4], 5000)

    def test_n2_waits_for_both_saved_samples_and_duplicate_processing(self):
        incomplete = {'unique_samples_saved': 25, 'delivery_ratio_pct': 100, 'duplicates_dropped_count': 0}
        complete = {**incomplete, 'duplicates_dropped_count': 5}
        client = Mock()
        with patch.object(bench, 'request_json', side_effect=[incomplete, complete]):
            row, passed = bench.measure_n2(Mock(), client, 'esp32-01', 42)
        self.assertTrue(passed)
        self.assertEqual(row[7], 'PASS')
        packets = [json.loads(call.args[1]) for call in client.publish.call_args_list]
        self.assertEqual(len(packets), 30)
        self.assertEqual(len({p['seq'] for p in packets}), 25)
        self.assertTrue(all(p['source'] == 'SIMULATED' and p['is_buffered_replay'] for p in packets))

    def test_n2_missing_samples_or_missing_duplicates_never_pass(self):
        self.assertFalse(bench.replay_complete({'unique_samples_saved': 24, 'delivery_ratio_pct': 96,
                                              'duplicates_dropped_count': 5}))
        with patch.object(bench, 'request_json', return_value={'unique_samples_saved': 25,
                  'delivery_ratio_pct': 100, 'duplicates_dropped_count': 0}):
            row, passed = bench.measure_n2(Mock(), Mock(), 'esp32-01', 42)
        self.assertFalse(passed)
        self.assertEqual(row[7], 'FAIL')

    def test_n3_rejected_ack_is_failure_even_when_fast(self):
        with patch.object(bench, 'request_json', side_effect=[{'command': {'id': 'cmd-1'}}, {'status': 'REJECTED'}]):
            rows, result = bench.measure_n3(Mock(), 'esp32-01', 1, ('demo', 'demo'))
        self.assertFalse(result['passed'])
        self.assertEqual(rows[0][2], 'REJECTED')

    def test_n3_pending_ack_times_out(self):
        def response(http, method, path, **kwargs):
            return {'command': {'id': 'cmd-1'}} if method == 'POST' else {'status': 'PENDING'}
        with patch.object(bench, 'request_json', side_effect=response):
            rows, result = bench.measure_n3(Mock(), 'esp32-01', 1, ('demo', 'demo'))
        self.assertFalse(result['passed'])
        self.assertGreaterEqual(rows[0][3], 3000)

    def test_http_errors_are_not_treated_as_successful_measurements(self):
        http = Mock()
        http.request.return_value.raise_for_status.side_effect = RuntimeError('HTTP 500')
        with self.assertRaisesRegex(RuntimeError, 'HTTP 500'):
            bench.request_json(http, 'GET', '/summary')

    def test_nearest_rank_percentile_and_empty_input(self):
        self.assertEqual(bench.percentile(list(range(1, 101))), 95)
        with self.assertRaises(ValueError):
            bench.percentile([])

    def test_csv_writer_preserves_headers_and_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result.csv'
            bench.write_csv(path, ['trial', 'source'], [[1, 'SIMULATED']])
            self.assertEqual(path.read_text().splitlines(), ['trial,source', '1,SIMULATED'])

    def test_unavailable_backend_writes_error_report_without_claiming_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            args = SimpleNamespace(output_dir=Path(directory), device_id='esp32-01',
                                   api_base='http://127.0.0.1:8000', mqtt_host='127.0.0.1',
                                   mqtt_port=1883, username='demo', password='private-value')
            with patch.dict('sys.modules', {'httpx': MagicMock()}), \
                 patch('paho.mqtt.client.Client'), \
                 patch.object(bench, 'request_json', side_effect=RuntimeError('Backend unavailable')):
                self.assertEqual(bench.run_benchmarks(args), 1)
            report_path = next(Path(directory).glob('*/summary.json'))
            report = json.loads(report_path.read_text(encoding='utf-8'))
            self.assertEqual(report['outcome'], 'ERROR')
            self.assertFalse(report['passed'])
            self.assertNotIn('private-value', report_path.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
