import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench.inputs.assessment import SourceInputReject
from basebench.runner.execute import check, run
from basebench.runner.fpzip import Codec

ROOT = Path(__file__).resolve().parents[2]
CLI = Path('/home/fzg/PycharmProjects/BaseTSBenchMark-Single/时序压缩BenchMark/FXRZ/Compressor-Executables/FPZIP/fpzip')


class FPZIPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.codec = Codec(ROOT)

    def test_cli_bitstream_parity(self):
        if not CLI.is_file():
            self.skipTest('FXRZ fpzip CLI is unavailable')
        env = dict(os.environ, LD_LIBRARY_PATH=str(ROOT / 'native/codecs/fpzip-fxrz-native/lib'))
        for dtype, code, scalar in [('float32', 'f', 'float'), ('float64', 'd', 'double')]:
            for rows, cols in [(17, 1), (7, 3)]:
                for prec in (0, 16):
                    with self.subTest(dtype=dtype, rows=rows, cols=cols, prec=prec):
                        raw = struct.pack(f'<{rows * cols}{code}', *(i * 0.1234567 - 1.3 for i in range(rows * cols)))
                        dims = ['-1', str(rows)] if cols == 1 else ['-2', str(cols), str(rows)]
                        args = [str(CLI), '-q', '-t', scalar, *dims]
                        if prec:
                            args += ['-p', str(prec)]
                        encoded = self.codec.encode(raw, dtype, rows, cols, prec).data
                        reference = subprocess.run(args, input=raw, capture_output=True, check=True, env=env).stdout
                        if prec:
                            self.assertEqual(encoded, reference)
                        else:
                            full = 32 if dtype == "float32" else 64
                            self.assertEqual(self.codec.encode(raw, dtype, rows, cols, full).data, reference)
                        decoded = self.codec.decode(reference, dtype, rows, cols).data
                        cli_decoded = subprocess.run([str(CLI), '-q', '-d'], input=encoded, capture_output=True, check=True, env=env).stdout
                        self.assertEqual(decoded, cli_decoded)
                        if prec == 0:
                            self.assertEqual(decoded, raw)
                        else:
                            self.assertNotEqual(decoded, raw)

    def config(self, dtype='float64', values='a,b\n1.234567,2.345678\n3.456789,4.567891\n', params=None):
        source = self.work / 'values.csv'
        source.write_text(values)
        config = self.work / 'config.json'
        doc = {'selection': 90, 'repetitions': 1, 'input': {'source': {'path': source.name, 'format': 'csv', 'header': True, 'dtype': dtype}}, 'params': params or {}}
        config.write_text(json.dumps(doc))
        return config, source, doc

    def test_table_run_recover(self):
        for dtype, code in [('float32', 'f'), ('float64', 'd')]:
            for prec in (0, 16):
                with self.subTest(dtype=dtype, prec=prec):
                    config, source, _ = self.config(dtype, params={'prec': prec})
                    info = check(config, ROOT)
                    self.assertEqual(tuple(info['shape']), (2, 2))
                    output = self.work / f'{dtype}-{prec}'
                    record = run(ROOT, config, output)
                    self.assertEqual(record['recovery_exact'], prec == 0)
                    frame = (output / 'frame.bin').read_bytes()
                    source.unlink()
                    target = self.work / 'recovered.bin'
                    subprocess.run([ROOT / 'bin/basebench', 'recover', '--run', output, '--output', target], capture_output=True, check=True)
                    self.assertEqual(target.read_bytes(), self.codec.decode(frame, dtype, 2, 2).data)
                    if not prec:
                        self.assertEqual(target.read_bytes(), struct.pack('<4' + code, 1.234567, 2.345678, 3.456789, 4.567891))

    def test_precision_validation(self):
        for dtype, prec in [('float32', 1), ('float32', 33), ('float64', 3), ('float64', 15), ('float64', 65)]:
            with self.subTest(dtype=dtype, prec=prec):
                config, _, _ = self.config(dtype, params={'prec': prec})
                with self.assertRaises(ValueError):
                    check(config, ROOT)

    def test_input_rejection(self):
        config, _, _ = self.config('int64', 'v\n1\n')
        with self.assertRaises(SourceInputReject):
            check(config, ROOT)
        config, _, doc = self.config(values='t,v\n1700000000000,1.25\n')
        doc['input']['source']['time'] = {'column': 't', 'unit': 'unix_ms'}
        config.write_text(json.dumps(doc))
        with self.assertRaisesRegex(SourceInputReject, 'only value delivery'):
            check(config, ROOT)
        doc['delivery'] = {'time_mode': 'only-v'}
        config.write_text(json.dumps(doc))
        self.assertEqual(check(config, ROOT)['time_delivery'], 'V')
