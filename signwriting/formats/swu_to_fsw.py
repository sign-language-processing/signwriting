from typing import List

from signwriting._rust import swu_to_fsw as _swu_to_fsw


def swu2fsw(swu_text: str) -> str:
    return _swu_to_fsw(swu_text)


def swu2key(swu_sym: str) -> str:
    symcode = ord(swu_sym) - 0x40001
    base = symcode // 96
    fill = (symcode - (base * 96)) // 16
    rotation = symcode - (base * 96) - (fill * 16)
    return f'S{hex(base + 0x100)[2:]}{hex(fill)[2:]}{hex(rotation)[2:]}'


def swu2num(swu_num: str) -> int:
    return ord(swu_num) - 0x1D80C + 250


def swu2coord(swu_coord: str) -> List[int]:
    return [swu2num(swu_coord[0]), swu2num(swu_coord[1])]
