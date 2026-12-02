import unittest

from basebench.runner import sz2
from tests.codecs._sz_cases import SzCases


class Sz2Tests(SzCases, unittest.TestCase):
    module = sz2
    selection = 89
    special = {'PW_REL': {'pw_rel_error_bound': .005}}
