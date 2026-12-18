import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts.mqtt_simulator import SmartGardenSimulator


class SimulatorTests(unittest.TestCase):
    def setUp(self):
        with patch('scripts.mqtt_simulator.mqtt.Client') as factory:
            self.sim = SmartGardenSimulator(boot_id=42)
            self.client = factory.return_value

    def command(self, command_type, payload=None, **extra):
        command = {'cmd_id': command_type, 'type': command_type, 'payload': payload or {}, **extra}
        self.sim._on_message(self.client, None, SimpleNamespace(payload=json.dumps(command).encode()))

    def acks(self):
        return [json.loads(c.kwargs['payload']) for c in self.client.publish.call_args_list if c.args[0].endswith('/ack')]

    def test_stop_interrupts_pumping_without_waiting_for_duration(self):
        self.sim.control_mode = 'MANUAL'
        with patch('scripts.mqtt_simulator.time.sleep', side_effect=AssertionError('blocking callback')):
            self.command('PUMP_ON', {'duration_ms': 10000})
            self.assertTrue(self.sim.pump_on)
            self.command('STOP', target_boot_id=-1, expires_uptime_ms=0)
        self.assertFalse(self.sim.pump_on)
        self.assertEqual(self.sim.control_mode, 'DISABLED')
        self.assertIsNone(self.sim.pending_pump_cmd)
        self.assertEqual(self.acks()[-1]['result'], 'EMERGENCY_STOP_EXECUTED')
        before = len(self.acks())
        self.sim._finish_manual_pump_if_due()
        self.assertEqual(len(self.acks()), before)

    def test_manual_pump_finishes_at_requested_deadline(self):
        self.sim.control_mode = 'MANUAL'
        with patch('scripts.mqtt_simulator.time.monotonic', return_value=100):
            self.command('PUMP_ON', {'duration_ms': 2000})
        with patch('scripts.mqtt_simulator.time.monotonic', return_value=101.9):
            self.sim._finish_manual_pump_if_due()
            self.assertTrue(self.sim.pump_on)
        with patch('scripts.mqtt_simulator.time.monotonic', return_value=102):
            self.sim._finish_manual_pump_if_due()
        self.assertFalse(self.sim.pump_on)
        self.assertEqual(self.acks()[-1]['result'], 'MANUAL_PUMP_COMPLETED')

    def test_low_water_rejects_manual_pump(self):
        self.sim.control_mode = 'MANUAL'
        self.sim.tank_ok = False
        self.command('PUMP_ON')
        self.assertFalse(self.sim.pump_on)
        self.assertEqual(self.acks()[-1]['status'], 'REJECTED')

    def test_invalid_duration_and_expired_command_are_rejected(self):
        self.sim.control_mode = 'MANUAL'
        self.command('PUMP_ON', {'duration_ms': -1})
        self.assertEqual(self.acks()[-1]['result'], 'INVALID_DURATION')
        self.command('SET_MODE', {'mode': 'AUTO'}, expires_uptime_ms=-1)
        self.assertEqual(self.acks()[-1]['result'], 'COMMAND_EXPIRED')

    def test_telemetry_is_labelled_simulated(self):
        self.sim.publish_telemetry_once()
        packet = json.loads(self.client.publish.call_args.kwargs['payload'])
        self.assertEqual(packet['source'], 'SIMULATED')
        self.assertEqual(packet['boot_id'], 42)


if __name__ == '__main__':
    unittest.main()
