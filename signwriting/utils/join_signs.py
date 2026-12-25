from collections import namedtuple
from functools import lru_cache
from typing import List, NamedTuple, Tuple, Union

from signwriting.formats.fsw_to_sign import fsw_to_sign
from signwriting.formats.sign_to_fsw import sign_to_fsw
from signwriting.types import Sign, SignSymbol
from signwriting.visualizer.visualize import get_symbol_size


class MeasuredSign(NamedTuple):
    symbols: Tuple[Tuple[str, Tuple[int, int]], ...]
    box: Tuple[int, int]
    min: Tuple[int, int]
    max: Tuple[int, int]


# Texts join the same few letters over and over, so each is parsed and measured only once.
@lru_cache(maxsize=4096)
def measure_sign(fsw: str) -> Union[MeasuredSign, None]:
    sign = fsw_to_sign(fsw)
    if not sign["symbols"]:
        return None
    symbols = tuple((symbol["symbol"], symbol["position"]) for symbol in sign["symbols"])
    ends = [tuple(map(sum, zip(position, get_symbol_size(symbol)))) for symbol, position in symbols]
    return MeasuredSign(
        symbols=symbols,
        box=sign["box"]["position"],
        min=tuple(map(min, zip(*(position for _, position in symbols)))),
        max=tuple(map(max, zip(*ends))))


# Tell how far to move each sign along an axis (0 is x, 1 is y) to have them after each other and centered on it.
def center_signs(signs: List[MeasuredSign], axis: int, spacing: int) -> Tuple[int, List[int]]:
    moves = []
    end = 0
    for sign in signs:
        moves.append(end + spacing - sign.min[axis])
        end += sign.box[axis] - sign.min[axis] + spacing

    start = min(sign.min[axis] + move for sign, move in zip(signs, moves))
    size = max(sign.max[axis] + move for sign, move in zip(signs, moves)) - start
    box = 500 + size // 2
    return box, [move + box - start - size for move in moves]


def join_signs(*fsws: str, axis: int, spacing: int = 0) -> str:
    signs = [sign for fsw in fsws if fsw is not None and (sign := measure_sign(fsw)) is not None]
    if not signs:
        return "M500x500"

    other = 1 - axis
    box, moves = center_signs(signs, axis, spacing)
    other_box = 500 + (max(sign.max[other] for sign in signs) - min(sign.min[other] for sign in signs)) // 2
    symbols = [{
        "symbol": symbol,
        "position": (x + move, y) if axis == 0 else (x, y + move)
    } for sign, move in zip(signs, moves) for symbol, (x, y) in sign.symbols]

    box_position = (box, other_box) if axis == 0 else (other_box, box)
    new_sign = {"box": {"symbol": "M", "position": box_position}, "symbols": symbols}
    return sign_to_fsw(new_sign, fix_out_of_range=False)  # callers rely on the raise to abstain


def join_signs_vertical(*fsws: str, spacing: int = 0):
    return join_signs(*fsws, axis=1, spacing=spacing)


def join_signs_horizontal(*fsws: str, spacing: int = 0):
    return join_signs(*fsws, axis=0, spacing=spacing)


Point = namedtuple("Point", ["x", "y"])


def sign_from_symbols(symbols: List[SignSymbol], fix_x=True, fix_y=True) -> Sign:
    min_p = Point(x=999, y=999)
    max_p = Point(x=0, y=0)
    for symbol in symbols:
        min_p = Point(x=min(min_p.x, symbol["position"][0]),
                      y=min(min_p.y, symbol["position"][1]))

        symbol_width, symbol_height = get_symbol_size(symbol["symbol"])
        max_p = Point(x=max(max_p.x, symbol["position"][0] + symbol_width),
                      y=max(max_p.y, symbol["position"][1] + symbol_height))

    box_p = Point(x=500 + (max_p.x - min_p.x) // 2,
                  y=500 + (max_p.y - min_p.y) // 2)
    box = {"symbol": "M", "position": box_p}
    size = Point(x=max_p.x - min_p.x,
                 y=max_p.y - min_p.y)

    for symbol in symbols:
        symbol_x, symbol_y = symbol["position"]
        if fix_x:
            symbol_x += box_p.x - min_p.x - size.x
        if fix_y:
            symbol_y += box_p.y - min_p.y - size.y
        symbol["position"] = (symbol_x, symbol_y)

    return {"box": box, "symbols": symbols}
