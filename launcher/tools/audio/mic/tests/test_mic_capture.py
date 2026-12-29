"""Tests the stdlib mic capture client: framing, base64 decode and the WAV it writes."""
import base64
import itertools
import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'device'))
sys.path.insert(0, str(Path(__file__).resolve().parents[5] / 'scripts/device/tests'))
import mic
from fake_serial import FakeConnection

class FrameTests(unittest.TestCase):
    def test_chunked_serial_and_wav(self):
        pcm = b'\x00\x80\xff\x7f'
        state = dict(rate=22050, samples=2, automute=[[0, 1]], regs={'0x14': 0})
        payload = (mic.BEGIN + json.dumps(dict(rate=22050, samples=2)) + '\nlog line\n' +
                   mic.DATA + base64.b64encode(pcm).decode() + '\n' + mic.STATE + json.dumps(state) + '\n' + mic.END + '\n').encode()
        chunk_bytes = 7
        port = FakeConnection(payload[offset:offset + chunk_bytes]
                              for offset in range(0, len(payload), chunk_bytes))
        self.assertEqual(mic.read_mic(port, 1, 0), (pcm, state))
        self.assertEqual(port.writes, [b'mic record 1 0\n'])
        with tempfile.TemporaryDirectory() as directory:
            out = mic.write_take(Path(directory) / 'take.wav', pcm, state)
            with wave.open(str(out)) as wav:
                self.assertEqual(wav.readframes(2), pcm)
                self.assertEqual(wav.getframerate(), state['rate'])
            self.assertEqual(json.loads(out.with_suffix('.json').read_text()), state)
    def test_a_take_that_waited_out_a_stall_is_read(self):
        payload = (mic.BEGIN + '{"rate":22050,"samples":1}\n' + mic.DATA + 'AAA=\n' +
                   mic.STATE + '{"rate":22050,"samples":1}\n' + mic.END + '\n').encode()
        clock = itertools.chain([0.0], itertools.repeat(1000.0))
        with mock.patch.object(mic.time, 'monotonic', side_effect=clock):
            pcm, _ = mic.read_mic(FakeConnection([payload]), 1, 0, timeout=120)
        self.assertEqual(pcm, b'\x00\x00')
    def test_reject_incomplete_or_corrupt(self):
        for body in (mic.DATA + '!!!!', mic.END):
            frame = mic.MicFrame()
            frame.feed(mic.BEGIN + '{"rate":22050,"samples":2}')
            with self.assertRaises(ValueError): frame.feed(body)
        with self.assertRaises(RuntimeError): mic.MicFrame().feed(mic.ERROR + 'capture failed')

if __name__ == '__main__': unittest.main()

class WriteTests(unittest.TestCase):
    def test_scheduled_write_wire_and_bounds(self):
        payload = (mic.BEGIN + '{"rate":22050,"samples":1}\n' + mic.DATA + 'AAA=\n' +
                   mic.STATE + '{"rate":22050,"samples":1,"writes":[[0,50,40]]}\n' + mic.END + '\n').encode()
        port = FakeConnection([payload])
        _, state = mic.read_mic(port, 1000, at=[(0, 0x32, 40), (900, 0x32, 0)])
        self.assertEqual(port.writes, [b'mic record 1000 at 0 50 40 at 900 50 0\n'])
        self.assertEqual(state['writes'], [[0, 50, 40]])
        port = FakeConnection([payload])
        mic.read_mic(port, 1000, 500, at=[(-500, 0x32, 40)])
        self.assertEqual(port.writes, [b'mic record 1000 500 at -500 50 40\n'])
        with self.assertRaises(ValueError):
            mic.read_mic(port, 1000, 500, at=[(-501, 0x32, 40)])
        port = FakeConnection([payload])
        mic.read_mic(port, 1000, at=[(-mic.DEFAULT_SETTLE_MS, 0x32, 40)])
        self.assertEqual(port.writes, [f'mic record 1000 at {-mic.DEFAULT_SETTLE_MS} 50 40\n'.encode()])
        for writes in ([(1000, 0, 0)], [(1001, 0, 0)], [(0, 256, 0)], [(0, 0, 256)], [(0, 0, 0)] * (mic.WRITES_MAX + 1)):
            with self.assertRaises(ValueError):
                mic.read_mic(port, 1000, at=writes)

    def test_scheduled_tone_wire_and_bounds(self):
        payload = (mic.BEGIN + '{"rate":22050,"samples":1}\n' + mic.DATA + 'AAA=\n' +
                   mic.STATE + '{"rate":22050,"samples":1}\n' + mic.END + '\n').encode()
        port = FakeConnection([payload])
        mic.read_mic(port, 4000, at=[(400, 'tone', 40, 80, 100), (750, 'tone', 202, 60, 60), (900, 50, 0)])
        self.assertEqual(port.writes, [b'mic record 4000 at 400 tone 40 80 100 at 750 tone 202 60 60 at 900 50 0\n'])
        port = FakeConnection([payload])
        mic.read_mic(port, 3000, 500, at=[(-500, 'tone', 1000, 3500, 100)])
        self.assertEqual(port.writes, [b'mic record 3000 500 at -500 tone 1000 3500 100\n'])
        for entry in ((-501, 'tone', 1000, 3500, 100), (-500, 'tone', 1000, 3501, 100)):
            with self.assertRaises(ValueError):
                mic.read_mic(port, 3000, 500, at=[entry])
        for entries in ([(0, 'tone', 0, 80, 100)], [(0, 'tone', mic.NYQUIST_HZ, 80, 100)],
                        [(0, 'tone', 40, 0, 100)], [(999, 'tone', 40, 80, 100)],
                        [(0, 'tone', 40, 80, 101)], [(0, 'tone', 40, 80)],
                        [(0, 'tone', 40, 80, 100)] * (mic.TONES_MAX + 1)):
            with self.assertRaises(ValueError):
                mic.read_mic(port, 1000, at=entries)
