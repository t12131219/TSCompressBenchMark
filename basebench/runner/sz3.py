from . import sz

CODECS = {"90": "SZ3"}


class Codec(sz.Codec):
    name = "SZ3"
    special_modes = {"L2": 5}
