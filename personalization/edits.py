"""Single keyboard slips. Only two short, confirmed spellings can form a pair."""
import re
from string import ascii_lowercase

_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
_KEYS = {key: (i + shift, r) for r, (row, shift) in
         enumerate(zip(_ROWS, (0, .25, .75))) for i, key in enumerate(row)}
NEAR = {a: "".join(b for b, (x, y) in _KEYS.items()
                  if b != a and abs(x-ax) <= 1 and abs(y-ay) <= 1)
        for a, (ax, ay) in _KEYS.items()}


def pattern(typed, code):
    """The signature generalizes a confirmed edit across unrelated words."""
    if (not re.fullmatch("[a-z]{4,24}", typed) or not re.fullmatch("[a-z]{3,24}", code)
            or typed == code or abs(len(typed) - len(code)) > 1):
        return ""
    i = 0
    while i < min(len(typed), len(code)) and typed[i] == code[i]:
        i += 1
    if len(typed) < len(code):
        return "missing:" + code[i] if typed[i:] == code[i+1:] else ""
    if len(typed) > len(code):
        return "extra:" + typed[i] if typed[i+1:] == code[i:] else ""
    if typed[i+1:] == code[i+1:] and code[i] in NEAR[typed[i]]:
        return "neighbor:" + typed[i] + code[i]
    if typed[i:i+2] == code[i:i+2][::-1] and typed[i+2:] == code[i+2:]:
        return "transpose:" + typed[i:i+2]
    return ""


def edits(s):
    for i, c in enumerate(s):
        left, right = s[:i], s[i+1:]
        yield left + right
        if right and right[0] != c:
            yield left + right[0] + c + right[1:]
        for near in NEAR[c]:
            yield left + near + right
    for i in range(len(s)+1):
        left, right = s[:i], s[i:]
        for c in ascii_lowercase:
            yield left + c + right
