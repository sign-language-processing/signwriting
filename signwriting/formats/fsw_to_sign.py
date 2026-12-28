from signwriting._rust import fsw_to_sign as _fsw_to_sign
from signwriting.types import Sign


def fsw_to_sign(fsw: str) -> Sign:
    return _fsw_to_sign(fsw)
