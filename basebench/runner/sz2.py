from . import sz

CODECS = {"89": "SZ2"}


class Codec(sz.Codec):
    name = "SZ2"
    special_modes = {"PW_REL": 10}
