import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from unittest.mock import patch

from basebench.runner import timed_models
from basebench.runner.execute import recover, run

ROOT = Path(__file__).resolve().parents[2]


class PmcTimeTests(unittest.TestCase):
    def test_segments_and_timestamp_order(self):
        for dtype, width in (('float32', 'f'), ('float64', 'd')):
            with self.subTest(dtype=dtype), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                source = work/'values.csv'
                source.write_text('t,v\n10,-10\n10,-8\n8,1\n17,3\n39,9\n')
                config = work/'config.json'
                config.write_text(json.dumps({'selection':60,'params':{'epsilon':2},'repetitions':2,
                    'input':{'source':{'path':source.name,'format':'csv','header':True,'dtype':dtype,'columns':['v'],
                                       'time':{'column':'t','unit':'unix_ms'}}}}))
                output = work/'run'
                record = run(ROOT, config, output)
                payload = (output/'frame.bin').read_bytes()
                ticks = struct.pack('<5q', 10, 10, 8, 17, 39)
                self.assertEqual(payload, b'PMT1\x05'+ticks+struct.pack('<BfBfBf', 2, -9, 2, 2, 1, 9))
                self.assertEqual(record['native_input_bytes'], 20)
                self.assertEqual(record['quality']['max_abs_error'], 1)
                stages = {s['name']:s for s in record['performance']['stages']}
                self.assertEqual(stages['codec_decode']['output_bytes'], 20)
                for key, sizes in (('pmc_float32_input', (40, 20)), ('pmc_float64_result', (20, 40))):
                    if dtype == 'float32':
                        self.assertNotIn(key, stages)
                    else:
                        stage = stages[key]
                        self.assertEqual((stage['input_bytes'], stage['output_bytes']), sizes)
                        self.assertEqual(stage['temporary_peak_bytes'], sizes[1])
                        self.assertEqual(stage['calls'], 2)
                        self.assertEqual(stage['scope'], 'adapter')
                source.unlink()
                restored = work/'values.bin'
                result = json.loads(subprocess.check_output([ROOT/'bin/basebench','recover','--run',output,
                                                              '--output',restored], cwd=work))
                self.assertEqual(restored.read_bytes(), struct.pack('<5'+width, -9, -9, 2, 2, 9))
                self.assertEqual(Path(result['time_axis_output']).read_bytes(), ticks)

    def test_frame_work_is_excluded_from_codec_time(self):
        from .test_swing_time import SwingTimeTests

        original_init = timed_models.Codec.__init__

        def init(codec, *args):
            original_init(codec, *args)
            for symbol in ("_encode", "_decode"):
                def instrument(*args, actual=getattr(codec, symbol)):
                    status = actual(*args)
                    report = args[-1]._obj
                    report.codec.wall_ns, report.codec.cpu_ns = 300, 200
                    report.axis.wall_ns, report.axis.cpu_ns = 9000, 8000
                    report.frame.wall_ns, report.frame.cpu_ns = 11000, 10000
                    return status
                setattr(codec, symbol, instrument)

        with tempfile.TemporaryDirectory() as tmp, patch.object(timed_models.Codec, "__init__", init):
            root = Path(tmp)
            for selection in (60, 62):
                with self.subTest(selection=selection):
                    work = root / str(selection)
                    work.mkdir()
                    config, _ = SwingTimeTests.config(work, "float64")
                    settings = json.loads(config.read_text())
                    settings["selection"] = selection
                    config.write_text(json.dumps(settings))
                    out = work / "run"
                    record = run(ROOT, config, out)
                    restored = recover(ROOT, out, work / "restored.bin")
                    forward = {s["name"]: s for s in record["performance"]["stages"]}
                    reverse = {s["name"]: s for s in restored["performance"]["stages"]}
                    for name in ("encode", "decode"):
                        self.assertEqual(record[f"{name}_ns_median"], 300)
                        self.assertEqual(record[f"{name}_cpu_ns_median"], 200)
                    self.assertEqual(reverse["codec_decode"]["wall_ns"], 300)
                    self.assertEqual(forward[timed_models.AXIS_PACK]["copied_bytes"], 32)
                    self.assertEqual(forward[timed_models.AXIS_PACK]["output_bytes"], 37)
                    self.assertEqual(forward[timed_models.FRAME_PACK]["output_bytes"], record["payload_bytes"] - 37)
                    self.assertEqual(forward[timed_models.FRAME_PACK]["copied_bytes"], 0)
                    self.assertEqual(forward["codec_encode"]["output_bytes"], reverse["codec_decode"]["input_bytes"])
                    self.assertEqual(reverse[timed_models.AXIS_UNPACK]["allocated_bytes"], 32)
                    self.assertEqual(reverse[timed_models.FRAME_UNPACK]["allocated_bytes"], 0)
                    self.assertEqual(reverse[timed_models.OUTPUT_COPY]["copied_bytes"], 64)
                    for name in (timed_models.AXIS_UNPACK, timed_models.FRAME_UNPACK, timed_models.OUTPUT_COPY):
                        for key in ("scope", "input_bytes", "output_bytes", "allocated_bytes", "copied_bytes"):
                            self.assertEqual(forward[name][key], reverse[name][key])

    def test_single_timestamp_preserves_signed_zero(self):
        from basebench.runner.timed_models import Codec
        codec = Codec(ROOT, '60')
        values, ticks = struct.pack('<f', -0.0), struct.pack('<q', -3)
        wire = codec.encode(values, 1, 'float32', ticks, {'epsilon':0}).data
        result, time_axis = codec.decode(wire, 1, 'float32')
        self.assertEqual((result.data, time_axis), (values, ticks))

    def test_float32_tolerance_above_1e20(self):
        from basebench.runner.timed_models import Codec, options
        scale = 2. ** 100
        values = struct.pack('<3f', -scale, scale, 8 * scale)
        ticks = struct.pack('<3q', 4, 4, 2)
        codec = Codec(ROOT, '60')
        settings = options('60', values, 3, 'float32', ticks, {'epsilon': 2 * scale})
        frame = codec.encode(values, 3, 'float32', ticks, settings).data
        self.assertEqual(frame, b'PMT1\x03' + ticks + struct.pack('<BfBf', 2, 0., 1, 8 * scale))
        result, restored_axis = codec.decode(frame, 3, 'float32')
        self.assertEqual((result.data, restored_axis), (struct.pack('<3f', 0., 0., 8 * scale), ticks))
        with self.assertRaisesRegex(ValueError, 'epsilon.*supported range'):
            options('60', values, 3, 'float32', ticks, {'epsilon': 2. ** 128})
