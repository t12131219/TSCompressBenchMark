import unittest

from basebench.runner import sz3
from tests.codecs._sz_cases import SzCases


class Sz3Tests(SzCases, unittest.TestCase):
    module = sz3
    selection = 90
    special = {'L2': {'l2_error_bound': .5}}
