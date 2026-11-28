from itertools import islice
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from basebench.runner.execute import run, recover, check
from basebench.runner.series import train
from basebench.runner.transforms import Codec, MODES

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT/'datasets/codec-input-fixtures-v2'

class SeriesOperationTests(unittest.TestCase):
    def test_transforms_accept_only_the_current_frame_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            doc = {'input': {'fixture': {'manifest': str(DATA / 'manifest.json'),
                                        'dataset': 'float64-1var-clean-05mb.csv'}, 'max_rows': 513},
                   'params': {'format': 'TSF1'}, 'repetitions': 1}
            for selection in MODES:
                with self.subTest(selection=selection):
                    doc['selection'] = selection
                    path.write_text(json.dumps(doc))
                    with self.assertRaisesRegex(ValueError, 'transform format must be TSF2'):
                        check(path, ROOT)
                    self.assertFalse((ROOT / 'configs/presets' / selection / 'tsf1.json').exists())

    def test_implicit_swing_requires_two_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "swing.json"
            config.write_text(json.dumps({"selection": 62, "input": {
                "fixture": {"manifest": str(DATA / "manifest.json"),
                            "dataset": "float64-1var-clean-05mb.csv"}, "max_rows": 1}}))
            with self.assertRaisesRegex(ValueError, "Swing requires 2 to"):
                check(config, ROOT)
            with self.assertRaisesRegex(ValueError, "Swing requires 2 to"):
                run(ROOT, config, config.with_suffix(""))
            from basebench.runner.transforms import options
            with self.assertRaisesRegex(RuntimeError, "Swing encode"):
                Codec(ROOT, "62").encode(struct.pack("<d", 1.0), 1, options("62", {}))

    def test_tsf2_implicit_models_measure_serialization_separately(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for name, selection, scalar_bytes in (("pmc-mr", "60", 4), ("swing", "62", 16)):
                with self.subTest(name=name):
                    config = ROOT / "examples" / f"{name}-f64.json"
                    out = work / name
                    record = run(ROOT, config, out)
                    recovered = recover(ROOT, out, out.with_suffix(".bin"))
                    frame = (out / "frame.bin").read_bytes()
                    self.assertEqual(struct.unpack_from("<I", frame, 36)[0], len(frame) - 40)
                    self.assertEqual(frame[40], MODES[selection])
                    at = 41

                    def read_count():
                        nonlocal at
                        value, shift = 0, 0
                        while True:
                            byte = frame[at]
                            at += 1
                            value |= (byte & 127) << shift
                            if byte < 128:
                                return value
                            shift += 7

                    rows = read_count()
                    covered = 0
                    segments = 0
                    while at < len(frame):
                        covered += read_count()
                        at += scalar_bytes
                        segments += 1
                    self.assertEqual((rows, covered, at), (recovered["rows"], recovered["rows"], len(frame)))
                    stages = {s["name"]: s for s in record["performance"]["stages"]}
                    reverse = {s["name"]: s for s in recovered["performance"]["stages"]}
                    packed, unpacked = stages["tsf2_pack_model"], stages["tsf2_unpack_model"]
                    self.assertEqual((packed["output_bytes"], packed["copied_bytes"]), (len(frame), 0))
                    self.assertEqual((unpacked["input_bytes"], unpacked["allocated_bytes"], unpacked["copied_bytes"]),
                                     (len(frame), 0, segments * scalar_bytes))
                    self.assertEqual(packed["input_bytes"], unpacked["output_bytes"])
                    self.assertEqual(stages["codec_encode"]["output_bytes"], packed["input_bytes"])
                    self.assertEqual(stages["codec_decode"]["input_bytes"], unpacked["output_bytes"])
                    self.assertEqual(reverse["codec_decode"]["input_bytes"], unpacked["output_bytes"])
                    self.assertGreaterEqual(stages["codec_encode"]["temporary_peak_bytes"], packed["input_bytes"])
                    for stage in (packed, unpacked):
                        self.assertEqual(stage["scope"], "framing")
                        self.assertGreater(stage["cpu_ns"], 0)
                    for key in ("scope", "input_bytes", "output_bytes", "allocated_bytes", "copied_bytes"):
                        self.assertEqual(unpacked[key], reverse[unpacked["name"]][key])

                    original_init = Codec.__init__

                    def init(codec, *args):
                        original_init(codec, *args)
                        for symbol in ("_encode_blocks", "_decode_blocks"):
                            def instrument(*args, actual=getattr(codec, symbol)):
                                rc = actual(*args)
                                report = args[-1]._obj
                                report.codec.wall_ns, report.codec.cpu_ns = 300, 200
                                report.frame.wall_ns, report.frame.cpu_ns = 9000, 8000
                                return rc
                            setattr(codec, symbol, instrument)

                    with patch.object(Codec, "__init__", init):
                        timed = run(ROOT, config, work / f"{name}-clock")
                    for direction in ("encode", "decode"):
                        self.assertEqual(timed[f"{direction}_ns_median"], 300)
                        self.assertEqual(timed[f"{direction}_cpu_ns_median"], 200)
                    self.assertEqual((work / f"{name}-clock" / "frame.bin").read_bytes(), frame)

    def test_tsf2_coefficient_stages_and_codec_times(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for name, width, haar in (("dft-f32", 4, False), ("waveletpacket-periodic", 8, True),
                                      ("paa-f64", 8, False), ("paa-segments", 8, False)):
                with self.subTest(name=name):
                    config = ROOT / "examples" / f"{name}.json"
                    if name == "paa-f64":
                        params = json.loads(config.read_text())
                        params["input"]["fixture"]["manifest"] = str(DATA / "manifest.json")
                        params["params"] = {"block_rows": 75, "keep_fraction": .2}
                        config = work / f"{name}.json"
                        config.write_text(json.dumps(params))
                    out = work / name
                    record = run(ROOT, config, out)
                    recovered = recover(ROOT, out, out.with_suffix(".bin"))
                    frame = (out / "frame.bin").read_bytes()
                    at, dense, retained, blocks = 40, 0, 0, []
                    while at < len(frame):
                        rows, _, total, kept = struct.unpack_from("<4I", frame, at)
                        at += 16 + kept * (4 + width)
                        dense += total * width
                        retained += kept * width
                        blocks.append(rows)
                    self.assertEqual(at, len(frame))
                    self.assertNotEqual(blocks[0], blocks[-1])
                    stages = {s["name"]: s for s in record["performance"]["stages"]}
                    reverse = {s["name"]: s for s in recovered["performance"]["stages"]}
                    packed, unpacked = (stages[name] for name in ("tsf2_pack_coefficients", "tsf2_unpack_coefficients"))
                    self.assertEqual((packed["input_bytes"], packed["output_bytes"], packed["copied_bytes"]),
                                     (retained, len(frame), 0))
                    self.assertGreaterEqual(packed["allocated_bytes"], len(frame))
                    self.assertEqual((unpacked["input_bytes"], unpacked["output_bytes"], unpacked["copied_bytes"]),
                                     (len(frame), dense, retained))
                    for stage in (packed, unpacked):
                        self.assertEqual(stage["scope"], "framing")
                        self.assertGreater(stage["cpu_ns"], 0)
                    if name.startswith("paa-"):
                        self.assertEqual(retained, dense)
                    if name == "paa-segments":
                        self.assertEqual(unpacked["temporary_peak_bytes"], 31 * width)
                    self.assertEqual(stages["codec_encode"]["output_bytes"], dense)
                    self.assertEqual(stages["codec_decode"]["input_bytes"], dense)
                    for key in ("scope", "input_bytes", "output_bytes", "allocated_bytes", "copied_bytes"):
                        self.assertEqual(unpacked[key], reverse[unpacked["name"]][key])
                    self.assertEqual("tsf2_prepare_haar_input" in stages, haar)
                    if haar:
                        self.assertEqual(stages["tsf2_prepare_haar_input"]["copied_bytes"], record["value_bytes"])

                    original_init = Codec.__init__

                    def init(codec, *args):
                        original_init(codec, *args)
                        for symbol in ("_paa_encode" if name == "paa-segments" else "_encode_blocks", "_decode_blocks"):
                            def instrument(*args, actual=getattr(codec, symbol)):
                                rc = actual(*args)
                                result = args[-1]._obj
                                result.codec.wall_ns, result.codec.cpu_ns = 300, 200
                                result.frame.wall_ns, result.frame.cpu_ns = 9000, 8000
                                return rc
                            setattr(codec, symbol, instrument)

                    with patch.object(Codec, "__init__", init):
                        timed = run(ROOT, config, work / f"{name}-clock")
                    for direction in ("encode", "decode"):
                        self.assertEqual(timed[f"{direction}_ns_median"], 300)
                        self.assertEqual(timed[f"{direction}_cpu_ns_median"], 200)
                    self.assertEqual((work / f"{name}-clock" / "frame.bin").read_bytes(), frame)

    def test_qabba_training_measures_preparation_for_each_series(self):
        manifest = DATA.with_name('codec-input-fixtures-v2-with-timestamp') / 'manifest.json'
        window = {'fixture': {'manifest': str(manifest), 'dataset': 'float64-4var-clean-05mb.csv'},
                  'max_rows': 128, 'value_column': 'value_1', 'time_axis': {'op': 'drop'}}
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / 'train.json'
            cfg.write_text(json.dumps({'selection': 43, 'input': window, 'training': {
                'method': 'agg', 'series': [{**window, 'skip_rows': 256, 'value_column': 'value_2'}],
            }}))
            record = train(ROOT, cfg, work / 'fit')
            stages = record['performance']['stages']
            for index in (1, 2):
                stages_by_name = {s['name']: s for s in stages if s.get('series') == index}
                prepare = stages_by_name['input_prepare']
                self.assertEqual(prepare['includes'], ['input_select_column', 'input_time_axis_drop'])
                self.assertEqual(prepare['output_bytes'], 128 * 8)
                self.assertEqual(stages_by_name['input_select_column']['output_bytes'], 128 * 8)
                self.assertEqual(stages_by_name['input_time_axis_drop']['input_bytes'], 128 * 8)
            packing, = (s for s in stages if s['name'] == 'qabba_join_training_series')
            self.assertEqual((packing['scope'], packing['direction']), ('adapter', 'forward'))
            for field in ('input_bytes', 'output_bytes', 'copied_bytes', 'allocated_bytes', 'temporary_peak_bytes'):
                self.assertEqual(packing[field], 256 * 8)
            self.assertEqual(stages[-2]['scope'], 'native_training')

    def test_qabba_multi_series_training_and_model_reuse(self):
        dataset = 'float64-1var-clean-05mb.csv'
        expected = {
            'kmeans': (355, '2a2a262626aaa22a02'),
            'sampled-kmeans': (369, '404048404800044000'),
        }
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            inference = work / 'inference.json'
            inference.write_text(json.dumps({'selection': 43, 'repetitions': 1, 'input': {
                'fixture': {'manifest': str(DATA / 'manifest.json'), 'dataset': dataset},
                'skip_rows': 630, 'max_rows': 257,
            }}))
            with (DATA / dataset).open() as values:
                training_values = ''.join(islice(values, 1 + 290 + 257))
            for method, (rows, symbols) in expected.items():
                with self.subTest(method=method):
                    case = work / method
                    case.mkdir()
                    source = case / 'training.csv'
                    source.write_text(training_values)
                    training_input = {'source': {'path': source.name, 'format': 'csv', 'header': True,
                                                 'dtype': 'float64', 'columns': ['value_1']}, 'max_rows': 257}
                    training = {'method': method, 'symbols': 3, 'seed': 42, 'n_jobs': 2,
                                'series': [{**training_input, 'skip_rows': 290}]}
                    if method == 'sampled-kmeans':
                        training['sample_rate'] = 0.5
                    path = case / 'training.json'
                    path.write_text(json.dumps({'selection': 43, 'params': {'max_len': 16},
                                               'input': {**training_input, 'skip_rows': 17}, 'training': training}))
                    record = train(ROOT, path, case / 'train')
                    stats = record['training_statistics']
                    self.assertEqual((stats['method'], stats['series_lengths'], stats['piece_counts']),
                                     (method, [257, 257], [32, 33]))
                    model = Path(record['model'])
                    self.assertEqual(model.read_bytes()[:4], b'QCB2')
                    source.unlink()

                    output = case / 'run'
                    result = run(ROOT, inference, output, model=model)
                    self.assertEqual(result['quality']['recovered_rows'], rows)
                    self.assertEqual((output / 'frame.bin').read_bytes()[85:], bytes.fromhex(symbols))
                    model.unlink()
                    target = case / 'out.bin'
                    restored = json.loads(subprocess.check_output([
                        ROOT / 'bin/basebench', 'recover', '--run', output, '--output', target,
                    ], cwd=case))
                    self.assertEqual((restored['rows'], restored['bytes']), (rows, rows * 8))
                    self.assertEqual(target.stat().st_size, rows * 8)
