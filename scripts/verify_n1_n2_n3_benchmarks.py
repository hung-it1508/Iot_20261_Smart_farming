"""Integration benchmarks using a SIMULATED MQTT node, not physical hardware.

N1: publish -> matching REST summary (does not measure browser rendering).
N2: replay 25 historical samples plus five duplicates (no real Wi-Fi outage).
N3: POST STOP -> simulated COMPLETED ACK visible through REST (no GPIO probe).
"""

import argparse
import csv
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parents[1]


def percentile(values, p=95):
    """Nearest-rank percentile; missing samples must never imply zero latency."""
    if not values:
        raise ValueError('Cannot calculate a percentile without samples')
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, math.ceil(p / 100 * len(ordered)) - 1))]


def request_json(http, method, path, timeout=5.0, **kwargs):
    response = http.request(method, path, timeout=timeout, **kwargs)
    response.raise_for_status()
    return response.json()


def wait_for(http, path, accept, timeout, terminal=lambda value: False):
    """Poll until the exact expected data, a terminal failure, or a deadline."""
    started = time.perf_counter()
    last = None
    while True:
        remaining = timeout - (time.perf_counter() - started)
        if remaining <= 0:
            return last, time.perf_counter() - started, False
        last = request_json(http, 'GET', path, timeout=min(5.0, remaining))
        elapsed = time.perf_counter() - started
        if accept(last):
            return last, elapsed, elapsed < timeout
        if terminal(last):
            return last, elapsed, False
        time.sleep(min(0.01, max(0, timeout - elapsed)))


def matching_sample(summary, device_id, boot_id, seq):
    sample = summary.get('latest_telemetry') or {}
    return (sample.get('device_id', device_id) == device_id
            and sample.get('boot_id') == boot_id and sample.get('seq') == seq)


def replay_complete(metrics):
    return (metrics.get('unique_samples_saved') == 25
            and metrics.get('delivery_ratio_pct', 0) >= 99
            and metrics.get('duplicates_dropped_count', 0) >= 5)


def make_sample(device_id, boot_id, seq, measured_at, uptime_ms, replay=False):
    return {
        'device_id': device_id, 'boot_id': boot_id, 'seq': seq,
        'uptime_ms': uptime_ms, 'measured_at': measured_at.isoformat(),
        'clock_synced': True, 'time_source': 'NTP', 'source': 'SIMULATED',
        'is_buffered_replay': replay,
        'sensors': {'soil_raw': 2100, 'soil_mv': 1800,
                    'soil_moisture_index': 45.0, 'tank_ok': True},
        'state': {'control_mode': 'AUTO', 'irrigation_state': 'IDLE',
                  'pump_output_on': False, 'cycle_pumped_ms': 0, 'safety_flags': []},
    }


def write_csv(path, headers, rows):
    with path.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)


def measure_n2(http, client, device_id, boot_id):
    topic = f'garden/{device_id}/telemetry'
    boot_epoch = datetime.now(timezone.utc) - timedelta(seconds=125)
    packets = [make_sample(device_id, boot_id, seq,
                           boot_epoch + timedelta(seconds=seq * 5), seq * 5000, True)
               for seq in range(1, 26)]
    started = time.perf_counter()
    for packet in packets + packets[:5]:
        client.publish(topic, json.dumps(packet), qos=1)
    metrics, _, passed = wait_for(
        http, f'/api/v1/devices/{device_id}/metrics/reliability?boot_id={boot_id}',
        replay_complete, 60.0,
    )
    elapsed = time.perf_counter() - started
    passed = passed and elapsed <= 60.0
    metrics = metrics or {}
    row = [boot_id, 25, 5, metrics.get('unique_samples_saved'),
           metrics.get('duplicates_dropped_count'), metrics.get('delivery_ratio_pct'),
           round(elapsed, 4), 'PASS' if passed else 'FAIL', 'SIMULATED']
    return row, passed


def measure_n1(http, client, device_id, boot_id, samples, uptime):
    rows = []
    for seq in range(26, 26 + samples):
        measured_at = datetime.now(timezone.utc)
        packet = make_sample(device_id, boot_id, seq, measured_at, uptime())
        started = time.perf_counter()
        client.publish(f'garden/{device_id}/telemetry', json.dumps(packet), qos=1)
        _, _, matched = wait_for(http, f'/api/v1/devices/{device_id}/summary',
                                lambda summary: matching_sample(summary, device_id, boot_id, seq), 5.0)
        latency = (time.perf_counter() - started) * 1000
        rows.append([seq, boot_id, measured_at.isoformat(), datetime.now(timezone.utc).isoformat(),
                     round(latency, 3), matched, 'SIMULATED'])
    p95 = percentile([row[4] for row in rows])
    return rows, {'p95_ms': p95, 'samples': len(rows),
                  'passed': all(row[5] for row in rows) and p95 < 5000}


def measure_n3(http, device_id, trials, auth):
    rows = []
    for trial in range(1, trials + 1):
        started = time.perf_counter()
        command = request_json(http, 'POST', f'/api/v1/devices/{device_id}/commands',
                               timeout=3.0, json={'type': 'STOP', 'payload': {}}, auth=auth)
        cmd_id = command['command']['id']
        remaining = max(0, 3.0 - (time.perf_counter() - started))
        final, _, completed = wait_for(
            http, f'/api/v1/devices/{device_id}/commands/{cmd_id}',
            lambda value: value.get('status') == 'COMPLETED', remaining,
            terminal=lambda value: value.get('status') in {'REJECTED', 'TIMEOUT'},
        )
        latency = (time.perf_counter() - started) * 1000
        passed = completed and latency < 3000
        rows.append([trial, cmd_id, (final or {}).get('status', 'TIMEOUT'),
                     round(latency, 3), passed, 'SIMULATED'])
    p95 = percentile([row[3] for row in rows])
    return rows, {'p95_ms': p95, 'trials': len(rows),
                  'passed': all(row[4] for row in rows) and p95 < 3000}


def run_benchmarks(args):
    # Delay optional dependencies so --help and pure offline checks work without httpx.
    import httpx
    import paho.mqtt.client as mqtt

    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    output = args.output_dir / run_id
    output.mkdir(parents=True, exist_ok=False)
    boot_id = uuid.uuid4().int & 0x7fffffff
    start_monotonic = time.monotonic() - 125.0
    uptime = lambda: int((time.monotonic() - start_monotonic) * 1000)
    subscribed = threading.Event()
    client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f'bench_{args.device_id}_{boot_id}')
    client.will_set(f'garden/{args.device_id}/status', json.dumps({'online': False}), qos=1, retain=True)

    import ssl
    ca = os.getenv("MQTT_CA_FILE", str(ROOT / "infra/mosquitto/config/tls/ca.crt"))
    client.tls_set(ca_certs=ca)
    if os.getenv("MQTT_DEVICE_PASSWORD"):
        client.username_pw_set(args.device_id, os.environ["MQTT_DEVICE_PASSWORD"])

    def on_connect(node, userdata, flags, reason_code, properties=None):
        if reason_code == 0:
            node.publish(f'garden/{args.device_id}/status', json.dumps({'online': True}), qos=1, retain=True)
            node.subscribe(f'garden/{args.device_id}/command', qos=1)

    def on_subscribe(node, userdata, mid, reason_codes, properties=None):
        if reason_codes and all(not code.is_failure for code in reason_codes):
            subscribed.set()

    def on_message(node, userdata, message):
        try:
            command = json.loads(message.payload.decode('utf-8'))
            if command.get('type') == 'STOP':
                ack = {'cmd_id': command['cmd_id'], 'device_id': args.device_id,
                       'boot_id': boot_id, 'uptime_ms': uptime(),
                       'acked_at': datetime.now(timezone.utc).isoformat(), 'status': 'COMPLETED',
                       'result': 'SIMULATED_STOP_COMPLETED', 'pump_output_on': False,
                       'control_mode': 'DISABLED'}
                node.publish(f'garden/{args.device_id}/ack', json.dumps(ack), qos=1)
        except (ValueError, KeyError, AttributeError) as exc:
            print(f'Ignored malformed MQTT command: {exc}', file=sys.stderr)

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    try:
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        revision = None
    report = {'run_id': run_id, 'started_at': datetime.now(timezone.utc).isoformat(),
              'source': 'SIMULATED', 'boot_id': boot_id, 'device_id': args.device_id,
              'api_base': args.api_base, 'mqtt_host': args.mqtt_host, 'mqtt_port': args.mqtt_port,
              'git_revision': revision, 'python': sys.version,
              'scopes': {'N1': 'MQTT publish to matching REST summary; no browser render timing',
                         'N2': 'Historical replay and deduplication; no real Wi-Fi outage',
                         'N3': 'HTTP command to simulated ACK; no physical GPIO measurement'}}
    loop_started = False
    connected = False
    try:
        with httpx.Client(base_url=args.api_base, verify=ssl.create_default_context(cafile=ca)) as http:
            request_json(http, 'GET', f'/api/v1/devices/{args.device_id}/summary')
            client.connect(args.mqtt_host, args.mqtt_port, keepalive=30)
            connected = True
            client.loop_start()
            loop_started = True
            if not subscribed.wait(5):
                raise TimeoutError('MQTT command subscription was not acknowledged')
            n2_row, n2_passed = measure_n2(http, client, args.device_id, boot_id)
            write_csv(output / 'evidence_n2_replay.csv',
                      ['boot_id', 'expected_unique', 'injected_duplicates', 'unique_saved',
                       'duplicates_dropped', 'delivery_ratio_pct', 'replay_seconds', 'result', 'source'], [n2_row])
            report['N2'] = {'passed': n2_passed, 'replay_seconds': n2_row[6]}
            n1_rows, report['N1'] = measure_n1(http, client, args.device_id, boot_id, args.samples, uptime)
            write_csv(output / 'evidence_n1_latency.csv',
                      ['seq', 'boot_id', 'measured_at', 'api_observed_at', 'api_visibility_ms', 'matched', 'source'], n1_rows)
            n3_rows, report['N3'] = measure_n3(http, args.device_id, args.trials, (args.username, args.password))
            write_csv(output / 'evidence_n3_stop_latency.csv',
                      ['trial', 'cmd_id', 'final_status', 'stop_roundtrip_ms', 'passed', 'source'], n3_rows)
            report['passed'] = all(report[name]['passed'] for name in ['N1', 'N2', 'N3'])
            report['outcome'] = 'PASS' if report['passed'] else 'FAIL'
    except Exception as exc:
        report['passed'] = False
        report['outcome'] = 'ERROR'
        report['error'] = str(exc)
    finally:
        if connected:
            try:
                info = client.publish(f'garden/{args.device_id}/status', json.dumps({'online': False}), qos=1, retain=True)
                info.wait_for_publish(timeout=1.0)
            except Exception as exc:
                report['cleanup_warning'] = str(exc)
            finally:
                client.disconnect()
        if loop_started:
            client.loop_stop()
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        (output / 'summary.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
    print(f"SIMULATED benchmark: {report['outcome']} | {output}")
    if report.get('error'):
        print(report['error'], file=sys.stderr)
    return 0 if report['passed'] else 1


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api-base', default='https://127.0.0.1:8000')
    parser.add_argument('--mqtt-host', default='127.0.0.1')
    parser.add_argument('--mqtt-port', type=int, default=8883)
    parser.add_argument('--device-id', default='esp32-01')
    parser.add_argument('--samples', type=int, default=100)
    parser.add_argument('--trials', type=int, default=20)
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'docs' / 'benchmark_runs')
    parser.add_argument('--username', default=os.getenv('SMART_GARDEN_USERNAME', 'admin'))
    parser.add_argument('--password', default=os.getenv('SMART_GARDEN_PASSWORD', ''))
    args = parser.parse_args()
    if args.samples < 1 or args.trials < 1:
        parser.error('--samples and --trials must be positive')
    return args


if __name__ == '__main__':
    try:
        sys.exit(run_benchmarks(parse_args()))
    except ImportError as exc:
        print(f'Missing dependency: {exc}. Run: python -m pip install -r scripts/requirements.txt', file=sys.stderr)
        sys.exit(2)
