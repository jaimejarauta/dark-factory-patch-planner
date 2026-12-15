"""Verifier's oracle for stage-2 version text and order, written from the spec text only.
key(eco, text) -> a sort key (equal keys = "the same version"); raises ValueError for text that is not a version."""
import functools
import re

ECOS = ("plain", "wren", "heron", "crane")
NUM = r"(?:0|[1-9][0-9]{0,8})"


def _num(s):
    if not re.fullmatch(NUM, s):
        raise ValueError(s)
    return int(s)


def plain_key(t):
    if not re.fullmatch(rf"{NUM}\.{NUM}\.{NUM}", t):
        raise ValueError(t)
    return tuple(int(x) for x in t.split("."))


IDENT = r"[0-9A-Za-z-]+"


@functools.total_ordering
class _Pre:
    """one wren pre-release identifier: numeric is newer than alphanumeric (spec rule 3)"""

    def __init__(self, s):
        self.num = s.isdigit() and s.isascii()
        self.v = int(s) if self.num else s

    def __eq__(self, o):
        return (self.num, self.v) == (o.num, o.v)

    def __hash__(self):
        return hash((self.num, self.v))

    def __lt__(self, o):
        if self.num != o.num:
            return not self.num  # alphanumeric older than numeric
        return self.v < o.v


def wren_key(t):
    m = re.fullmatch(rf"({NUM})\.({NUM})\.({NUM})(?:-({IDENT}(?:\.{IDENT})*))?(?:\+({IDENT}(?:\.{IDENT})*))?", t)
    if not m:
        raise ValueError(t)
    core = tuple(int(m.group(i)) for i in (1, 2, 3))
    pre = m.group(4)
    if pre is None:
        return (core, 1, ())
    ids = pre.split(".")
    for i in ids:
        if i.isdigit():
            _num(i)
    return (core, 0, tuple(_Pre(i) for i in ids))


HSUF = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}


def heron_key(t):
    m = re.fullmatch(rf"(?:({NUM})!)?({NUM}(?:\.{NUM}){{0,4}})(?:(a|b|rc)({NUM})|\.(post|dev)({NUM}))?", t)
    if not m:
        raise ValueError(t)
    ep = int(m.group(1) or 0)
    rel = [int(x) for x in m.group(2).split(".")]
    while rel and rel[-1] == 0:
        rel.pop()
    kind = m.group(3) or m.group(5)
    n = m.group(4) or m.group(6)
    return (ep, tuple(rel), HSUF[kind], int(n) if n is not None else 0)


def _cchar(c):
    if c == "~":
        return (0, "")
    if c.isalpha():
        return (2, c)
    if c == ".":
        return (3, "")
    if c == "+":
        return (4, "")
    raise ValueError(c)


def _crun_nd(s):
    # end of run sits between ~ and letters: append a terminator ranking (1,"")
    return tuple(_cchar(c) for c in s) + ((1, ""),)


_EMPTY = (((1, ""),), 0)


@functools.total_ordering
class _CPart:
    """crane part: runs compared in turn; a missing run is an empty non-digit run and an empty digit run"""

    def __init__(self, runs):
        self.runs = runs

    def _pad(self, o):
        n = max(len(self.runs), len(o.runs))
        return (self.runs + (_EMPTY,) * (n - len(self.runs)), o.runs + (_EMPTY,) * (n - len(o.runs)))

    def __eq__(self, o):
        a, b = self._pad(o)
        return a == b

    def __lt__(self, o):
        a, b = self._pad(o)
        return a < b

    def __hash__(self):
        return hash(self.runs)


def _cpart(s):
    out = [(_crun_nd(nd), int(dg) if dg else 0) for nd, dg in re.findall(r"([^0-9]*)([0-9]*)", s)]
    while out and out[-1] == _EMPTY:
        out.pop()
    return _CPart(tuple(out))


CR = r"[0-9A-Za-z.+~]+"


def crane_key(t):
    m = re.fullmatch(rf"(?:({NUM}):)?([0-9]{CR[:-1]}*)(?:-({CR}))?", t)
    if not m:
        raise ValueError(t)
    up, rev = m.group(2), m.group(3) if m.group(3) is not None else "0"
    for part in (up, rev):
        for d in re.findall(r"[0-9]+", part):
            if len(d) > 9:
                raise ValueError(t)
    return (int(m.group(1) or 0), _cpart(up), _cpart(rev))


KEYS = {"plain": plain_key, "wren": wren_key, "heron": heron_key, "crane": crane_key}


def key(eco, text):
    if not isinstance(text, str) or len(text) > 64 or not text.isascii():
        raise ValueError(text)
    return KEYS[eco](text)


def _selftest():
    def lt(eco, *vs):
        ks = [key(eco, v) for v in vs]
        for a, b, x, y in zip(ks, ks[1:], vs, vs[1:]):
            assert a < b, (eco, x, y)

    def eq(eco, a, b):
        assert key(eco, a) == key(eco, b), (eco, a, b)

    def bad(eco, *vs):
        for v in vs:
            try:
                key(eco, v)
            except ValueError:
                continue
            raise AssertionError((eco, v, "should be invalid"))
    lt("plain", "1.9.0", "1.10.0")
    lt("wren", "1.0.0-alpha", "1.0.0-alpha.beta", "1.0.0-alpha.1", "1.0.0-beta", "1.0.0-beta.2", "1.0.0-beta.11",
       "1.0.0-rc.1", "1.0.0-1", "1.0.0", "1.0.1-0", "1.0.1")
    lt("wren", "1.0.0-A", "1.0.0-Z", "1.0.0-a", "1.0.0-rc", "1.0.0-rc.1", "1.0.0-rc.1.a")
    lt("wren", "1.0.0--", "1.0.0-0a", "1.0.0-a")
    eq("wren", "1.4.0+exp.7", "1.4.0")
    eq("wren", "1.4.0-rc.2+exp.7", "1.4.0-rc.2+other")
    bad("wren", "1.0.0-01", "1.0.0-", "1.0.0+", "1.0.0-a..b", "1.0.0-a_b", "01.0.0", "1.0", "v1.0.0", "1.0.0-1234567890",
        "1.0.0-rc.1+", "1.0.0+a+b", " 1.0.0")
    key("wren", "1.0.0+001")
    key("wren", "1.0.0-x-y.7.z-92")
    lt("heron", "1.0.dev0", "1.0a1", "1.0a2", "1.0a10", "1.0b1", "1.0rc1", "1.0", "1.0.post0", "1.0.post1", "1.0.1",
       "2.0", "1!0.1")
    eq("heron", "1.0", "1.0.0")
    eq("heron", "1", "1.0.0.0.0")
    eq("heron", "0!2.0", "2.0")
    eq("heron", "2.0rc1", "2.0.0rc1")
    bad("heron", "1.2.3.4.5.6", "2.0rc", "2.0-rc1", "2.0RC1", "2.0c1", "2.0rc1.post1", "01.0", "1.01", "1!", "!1", "v1.0",
        "2.0.rc1", "2.0post1", "2.0.post", "1.0a01", "1.0 a1", "1.0.dev", "01!1.0")
    key("heron", "1.2.3.4.5")
    lt("crane", "1.0~rc1", "1.0", "1.0a", "1.0b", "1.0.", "1.0+")
    lt("crane", "1.0~~", "1.0~", "1.0", "1.0.0")
    lt("crane", "1.0Z", "1.0a")
    lt("crane", "1.2-1", "1.2-2", "1.2-10", "1.2.0-0", "1:0.1")
    lt("crane", "1.0-1~", "1.0-1")
    eq("crane", "1.002", "1.2")
    eq("crane", "1.2-0", "1.2")
    eq("crane", "0:1.2", "1.2")
    eq("crane", "1.2-00", "1.2")
    bad("crane", "1.2-3-4", "1.1234567890", "a1", "~1", "01:1.0", ":1.0", "1:", "1.0-", "1.0_1", "", "1.0 ", "1:a")
    key("crane", "2:0.9~rc1-1")
    key("crane", "1.10+dfsg.1")
    key("crane", "1.0-a")
    key("crane", "1" + "a" * 63)
    bad("crane", "1" + "a" * 64)
    print("vers selftest ok")


if __name__ == "__main__":
    _selftest()
