"""A compact spreadsheet formula engine (Excel syntax), no Qt.

Supports numbers, strings, booleans, cell references (A1, $A$1, Sheet2!B3,
'My sheet'!C4), ranges, the usual operators (+ - * / ^ & % comparisons) and a
broad set of functions. Values are cached per evaluation pass; any edit clears
the cache (only visible cells are evaluated, so this stays cheap).
"""
from __future__ import annotations

import datetime as _dt
import math
import random
import re
import statistics


class ErrorValue(str):
    pass


DIV0, VALUE, REF, NAME, NA, NUM, CYCLE = (ErrorValue(e) for e in
                                          ("#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#N/A", "#NUM!", "#CYCLE!"))


class FormulaError(Exception):
    def __init__(self, err: ErrorValue):
        super().__init__(err)
        self.err = err


# --------------------------------------------------------------------------
# references
# --------------------------------------------------------------------------

def col_to_index(col: str) -> int:
    n = 0
    for ch in col.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def index_to_col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def cell_name(r: int, c: int) -> str:
    return f"{index_to_col(c)}{r + 1}"


_REF_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+)$")


def parse_ref(s: str):
    m = _REF_RE.match(s)
    if not m:
        return None
    return int(m.group(2)) - 1, col_to_index(m.group(1))


# --------------------------------------------------------------------------
# tokenizer and parser
# --------------------------------------------------------------------------

_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<str>"(?:[^"]|"")*")
  | (?P<sheetref>(?:'(?:[^']|'')+'|[A-Za-z_][\w.]*)!\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?)
  | (?P<range>\$?[A-Za-z]{1,3}\$?\d+:\$?[A-Za-z]{1,3}\$?\d+)
  | (?P<num>\d+(?:\.\d*)?(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)
  | (?P<func>[A-Za-z_][A-Za-z0-9_.]*(?=\s*\())
  | (?P<ref>\$?[A-Za-z]{1,3}\$?\d+)
  | (?P<bool>TRUE|FALSE|true|false)
  | (?P<err>\#(?:DIV/0!|VALUE!|REF!|NAME\?|N/A|NUM!))
  | (?P<op><>|<=|>=|[-+*/^&=<>%(),;:])
  | (?P<name>[A-Za-z_][A-Za-z0-9_.]*)
""", re.X)


def tokenize(src: str):
    pos, out = 0, []
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m:
            raise FormulaError(NAME)
        kind = m.lastgroup
        if kind != "ws":
            out.append((kind, m.group(kind)))
        pos = m.end()
    return out


class _Parser:
    def __init__(self, tokens):
        self.t = tokens
        self.i = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expect(self, val):
        k, v = self.take()
        if v != val:
            raise FormulaError(VALUE)

    def parse(self):
        node = self.comparison()
        if self.i != len(self.t):
            raise FormulaError(VALUE)
        return node

    def comparison(self):
        node = self.concat()
        while self.peek()[1] in ("=", "<>", "<", ">", "<=", ">="):
            op = self.take()[1]
            node = ("bin", op, node, self.concat())
        return node

    def concat(self):
        node = self.additive()
        while self.peek()[1] == "&":
            self.take()
            node = ("bin", "&", node, self.additive())
        return node

    def additive(self):
        node = self.term()
        while self.peek()[1] in ("+", "-"):
            op = self.take()[1]
            node = ("bin", op, node, self.term())
        return node

    def term(self):
        node = self.power()
        while self.peek()[1] in ("*", "/"):
            op = self.take()[1]
            node = ("bin", op, node, self.power())
        return node

    def power(self):
        node = self.unary()
        while self.peek()[1] == "^":
            self.take()
            node = ("bin", "^", node, self.unary())
        return node

    def unary(self):
        if self.peek()[1] in ("-", "+"):
            op = self.take()[1]
            node = self.unary()
            return ("neg", node) if op == "-" else node
        return self.postfix()

    def postfix(self):
        node = self.primary()
        while self.peek()[1] == "%":
            self.take()
            node = ("bin", "/", node, ("num", 100.0))
        return node

    def primary(self):
        kind, val = self.take()
        if kind == "num":
            return ("num", float(val))
        if kind == "str":
            return ("str", val[1:-1].replace('""', '"'))
        if kind == "bool":
            return ("bool", val.upper() == "TRUE")
        if kind == "err":
            return ("err", ErrorValue(val))
        if kind == "ref":
            r, c = parse_ref(val)
            return ("ref", None, r, c)
        if kind == "range":
            a, b = val.split(":")
            (r1, c1), (r2, c2) = parse_ref(a), parse_ref(b)
            return ("range", None, min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2))
        if kind == "sheetref":
            sheet, ref = val.rsplit("!", 1)
            if sheet.startswith("'"):
                sheet = sheet[1:-1].replace("''", "'")
            if ":" in ref:
                a, b = ref.split(":")
                (r1, c1), (r2, c2) = parse_ref(a), parse_ref(b)
                return ("range", sheet, min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2))
            r, c = parse_ref(ref)
            return ("ref", sheet, r, c)
        if kind == "func":
            name = val.upper()
            self.expect("(")
            args = []
            if self.peek()[1] != ")":
                while True:
                    if self.peek()[1] in (",", ";"):
                        args.append(("blank",))
                    else:
                        args.append(self.comparison())
                    if self.peek()[1] in (",", ";"):
                        self.take()
                        continue
                    break
            self.expect(")")
            return ("func", name, args)
        if val == "(":
            node = self.comparison()
            self.expect(")")
            return node
        if kind == "name":
            up = val.upper()
            if up == "PI":
                return ("num", math.pi)
            raise FormulaError(NAME)
        raise FormulaError(VALUE)


_ast_cache: dict[str, object] = {}


def parse(formula: str):
    ast = _ast_cache.get(formula)
    if ast is None:
        body = formula[1:] if formula.startswith("=") else formula
        ast = _Parser(tokenize(body)).parse()
        if len(_ast_cache) > 20000:
            _ast_cache.clear()
        _ast_cache[formula] = ast
    return ast


# --------------------------------------------------------------------------
# literal parsing
# --------------------------------------------------------------------------

def literal(raw: str):
    """Typed value of a non-formula cell input."""
    if raw is None:
        return None
    s = raw.strip()
    if s == "":
        return None
    up = s.upper()
    if up in ("TRUE", "FALSE"):
        return up == "TRUE"
    t = s.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", s) else s
    try:
        if re.fullmatch(r"-?\d+", t) and not (len(t) > 1 and t.lstrip("-").startswith("0")):
            return int(t)
        if re.fullmatch(r"-?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", t):
            return float(t)
        if t.endswith("%") and re.fullmatch(r"-?\d+(\.\d+)?%", t):
            return float(t[:-1]) / 100.0
    except ValueError:
        pass
    return raw


# --------------------------------------------------------------------------
# evaluation helpers
# --------------------------------------------------------------------------

EPOCH = _dt.date(1899, 12, 30)


def to_serial(d) -> float:
    if isinstance(d, _dt.datetime):
        delta = d - _dt.datetime(1899, 12, 30)
        return delta.days + delta.seconds / 86400.0
    return float((d - EPOCH).days)


def from_serial(v: float) -> _dt.date:
    return EPOCH + _dt.timedelta(days=int(v))


def _flatten(v):
    if isinstance(v, list):
        for row in v:
            if isinstance(row, list):
                yield from row
            else:
                yield row
    else:
        yield v


def _num(v):
    if isinstance(v, ErrorValue):
        raise FormulaError(v)
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        lit = literal(v)
        if isinstance(lit, (int, float)) and not isinstance(lit, bool):
            return float(lit)
    raise FormulaError(VALUE)


def _text(v) -> str:
    if isinstance(v, ErrorValue):
        raise FormulaError(v)
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        return fmt_general(v)
    return str(v)


def _bool(v) -> bool:
    if isinstance(v, ErrorValue):
        raise FormulaError(v)
    if isinstance(v, str):
        if v.upper() in ("TRUE", "FALSE"):
            return v.upper() == "TRUE"
        raise FormulaError(VALUE)
    return bool(v)


def fmt_general(v) -> str:
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v or math.isinf(v):
            return "#NUM!"
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        s = f"{v:.10g}"
        return s
    return "" if v is None else str(v)


def _numbers(args):
    """Numeric values from arguments, skipping text/blank cells inside ranges (Excel semantics)."""
    out = []
    for a in args:
        if isinstance(a, list):
            for v in _flatten(a):
                if isinstance(v, ErrorValue):
                    raise FormulaError(v)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    out.append(float(v))
        else:
            out.append(_num(a))
    return out


def _criteria(crit):
    """Build a predicate from an Excel criteria value like '>5', '<>x', 'ab*'."""
    if isinstance(crit, (int, float)) and not isinstance(crit, bool):
        return lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) == float(crit)
    s = _text(crit)
    m = re.match(r"^(<=|>=|<>|<|>|=)?(.*)$", s, re.S)
    op, rhs = m.group(1) or "=", m.group(2)
    num = literal(rhs)
    if isinstance(num, (int, float)) and not isinstance(num, bool):
        n = float(num)

        def pred(v):
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                return op == "<>"
            v = float(v)
            return {"=": v == n, "<>": v != n, "<": v < n, ">": v > n, "<=": v <= n, ">=": v >= n}[op]
        return pred
    pattern = None
    if "*" in rhs or "?" in rhs:
        pattern = re.compile("^" + re.escape(rhs).replace(r"\*", ".*").replace(r"\?", ".") + "$", re.I | re.S)

    def tpred(v):
        t = _text(v) if not isinstance(v, ErrorValue) else str(v)
        eq = bool(pattern.match(t)) if pattern else t.lower() == rhs.lower()
        if op == "=":
            return eq
        if op == "<>":
            return not eq
        return {"<": t.lower() < rhs.lower(), ">": t.lower() > rhs.lower(),
                "<=": t.lower() <= rhs.lower(), ">=": t.lower() >= rhs.lower()}[op]
    return tpred


def _grid(v):
    if isinstance(v, list):
        return v if v and isinstance(v[0], list) else [v]
    return [[v]]


# --------------------------------------------------------------------------
# engine
# --------------------------------------------------------------------------

class Engine:
    """Evaluates cells of a workbook-like object.

    book must provide  sheet_names() -> list[str]  and  raw(sheet, r, c) -> str | None.
    """

    def __init__(self, book):
        self.book = book
        self.cache: dict = {}
        self._stack: set = set()

    def invalidate(self) -> None:
        self.cache.clear()

    def value(self, sheet: str, r: int, c: int):
        key = (sheet, r, c)
        if key in self.cache:
            return self.cache[key]
        raw = self.book.raw(sheet, r, c)
        if raw is None or raw == "":
            return None
        if not (isinstance(raw, str) and raw.startswith("=") and len(raw) > 1):
            v = literal(raw) if isinstance(raw, str) else raw
            self.cache[key] = v
            return v
        if key in self._stack:
            return CYCLE
        self._stack.add(key)
        try:
            v = self._eval(parse(raw), sheet)
            if isinstance(v, list):
                v = next(_flatten(v), None)
            if isinstance(v, float) and (v != v or math.isinf(v)):
                v = NUM
        except FormulaError as e:
            v = e.err
        except RecursionError:
            v = CYCLE
        except Exception:
            v = VALUE
        finally:
            self._stack.discard(key)
        self.cache[key] = v
        return v

    def _sheet(self, name, cur):
        if name is None:
            return cur
        for s in self.book.sheet_names():
            if s.lower() == name.lower():
                return s
        raise FormulaError(REF)

    def _eval(self, node, sheet):
        t = node[0]
        if t == "num":
            return node[1]
        if t in ("str", "bool", "err"):
            return node[1]
        if t == "blank":
            return None
        if t == "ref":
            return self.value(self._sheet(node[1], sheet), node[2], node[3])
        if t == "range":
            s = self._sheet(node[1], sheet)
            _, _, r1, c1, r2, c2 = node
            if (r2 - r1 + 1) * (c2 - c1 + 1) > 2_000_000:
                raise FormulaError(REF)
            r2 = min(r2, r1 + self._used_rows(s))
            return [[self.value(s, r, c) for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1)]
        if t == "neg":
            return -_num(self._eval(node[1], sheet))
        if t == "bin":
            return self._binop(node[1], self._eval(node[2], sheet), self._eval(node[3], sheet))
        if t == "func":
            return self._call(node[1], node[2], sheet)
        raise FormulaError(VALUE)

    def _used_rows(self, sheet):
        f = getattr(self.book, "used_rows", None)
        return f(sheet) if f else 100000

    def _binop(self, op, a, b):
        if isinstance(a, list):
            a = next(_flatten(a), None)
        if isinstance(b, list):
            b = next(_flatten(b), None)
        for v in (a, b):
            if isinstance(v, ErrorValue):
                raise FormulaError(v)
        if op == "&":
            return _text(a) + _text(b)
        if op in ("=", "<>", "<", ">", "<=", ">="):
            def norm(v):
                if v is None:
                    return 0.0 if isinstance(a if v is b else b, (int, float)) else ""
                if isinstance(v, bool):
                    return (2, v)
                if isinstance(v, (int, float)):
                    return (0, float(v))
                return (1, str(v).lower())
            x, y = norm(a), norm(b)
            if not isinstance(x, tuple):
                x = (0, x) if isinstance(x, float) else (1, x)
            if not isinstance(y, tuple):
                y = (0, y) if isinstance(y, float) else (1, y)
            return {"=": x == y, "<>": x != y, "<": x < y, ">": x > y, "<=": x <= y, ">=": x >= y}[op]
        x, y = _num(a), _num(b)
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        if op == "/":
            if y == 0:
                raise FormulaError(DIV0)
            return x / y
        if op == "^":
            try:
                return math.pow(x, y)
            except (OverflowError, ValueError):
                raise FormulaError(NUM)
        raise FormulaError(VALUE)

    # -- functions ---------------------------------------------------------
    def _call(self, name, args, sheet):
        lazy = {"IF", "IFERROR", "IFNA", "CHOOSE", "AND", "OR", "IFS"}
        if name in lazy:
            return self._lazy(name, args, sheet)
        vals = [self._eval(a, sheet) for a in args]
        fn = FUNCS.get(name)
        if fn is None:
            raise FormulaError(NAME)
        return fn(*vals)

    def _lazy(self, name, args, sheet):
        ev = lambda a: self._eval(a, sheet)  # noqa: E731
        if name == "IF":
            cond = _bool(ev(args[0])) if args else False
            if cond:
                return ev(args[1]) if len(args) > 1 else True
            return ev(args[2]) if len(args) > 2 else False
        if name in ("IFERROR", "IFNA"):
            try:
                v = ev(args[0])
                if isinstance(v, list):
                    v = next(_flatten(v), None)
                if isinstance(v, ErrorValue) and (name == "IFERROR" or v == NA):
                    return ev(args[1])
                return v
            except FormulaError as e:
                if name == "IFERROR" or e.err == NA:
                    return ev(args[1])
                raise
        if name == "IFS":
            for i in range(0, len(args) - 1, 2):
                if _bool(ev(args[i])):
                    return ev(args[i + 1])
            raise FormulaError(NA)
        if name == "CHOOSE":
            idx = int(_num(ev(args[0])))
            if idx < 1 or idx >= len(args):
                raise FormulaError(VALUE)
            return ev(args[idx])
        if name in ("AND", "OR"):
            res = [_bool(v) for a in args for v in _flatten(ev(a)) if v is not None and not isinstance(v, str)]
            if not res:
                raise FormulaError(VALUE)
            return all(res) if name == "AND" else any(res)
        raise FormulaError(NAME)


def _round(x, digits=0, mode="half"):
    x, d = _num(x), int(_num(digits))
    f = 10 ** d
    if mode == "up":
        return math.copysign(math.ceil(abs(x) * f - 1e-9) / f, x)
    if mode == "down":
        return math.copysign(math.floor(abs(x) * f + 1e-9) / f, x)
    return math.copysign(math.floor(abs(x) * f + 0.5) / f, x)


def _vlookup(key, table, col, approx=True, horizontal=False):
    grid = _grid(table)
    if horizontal:
        grid = [list(r) for r in zip(*grid)]
    col = int(_num(col))
    approx = _bool(approx) if approx is not None else True
    if col < 1 or (grid and col > len(grid[0])):
        raise FormulaError(REF)
    match = None
    for row in grid:
        v = row[0]
        if approx:
            try:
                if isinstance(key, (int, float)) and isinstance(v, (int, float)):
                    if float(v) <= float(key):
                        match = row
                    else:
                        break
                elif _text(v).lower() <= _text(key).lower():
                    match = row
            except FormulaError:
                continue
        elif _criteria(key)(v) if isinstance(key, str) and ("*" in key or "?" in key) else (
                (isinstance(v, (int, float)) and isinstance(key, (int, float)) and float(v) == float(key))
                or _text(v).lower() == _text(key).lower()):
            match = row
            break
    if match is None:
        raise FormulaError(NA)
    return match[col - 1]


def _match(key, arr, mtype=1):
    items = list(_flatten(arr))
    mtype = int(_num(mtype)) if mtype is not None else 1
    if mtype == 0:
        pred = _criteria(key) if isinstance(key, str) else (lambda v: isinstance(v, (int, float)) and float(v) == float(key))
        for i, v in enumerate(items):
            if pred(v):
                return i + 1
        raise FormulaError(NA)
    best = None
    for i, v in enumerate(items):
        try:
            if (mtype == 1 and _num(v) <= _num(key)) or (mtype == -1 and _num(v) >= _num(key)):
                best = i + 1
        except FormulaError:
            continue
    if best is None:
        raise FormulaError(NA)
    return best


def _index(arr, r, c=None):
    grid = _grid(arr)
    r = int(_num(r))
    c = int(_num(c)) if c is not None else 1
    if len(grid) == 1 and c == 1 and r > 1:
        r, c = 1, r
    try:
        return grid[r - 1][c - 1]
    except IndexError:
        raise FormulaError(REF)


def _if_agg(rng, crit, sum_rng=None, kind="sum"):
    grid = _grid(rng)
    sgrid = _grid(sum_rng) if sum_rng is not None else grid
    pred = _criteria(crit)
    vals = []
    for ri, row in enumerate(grid):
        for ci, v in enumerate(row):
            if pred(v):
                try:
                    vals.append(sgrid[ri][ci])
                except IndexError:
                    pass
    if kind == "count":
        return len(vals)
    nums = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if kind == "avg":
        if not nums:
            raise FormulaError(DIV0)
        return sum(nums) / len(nums)
    return sum(nums)


def _ifs_agg(kind, *args):
    if kind == "count":
        pairs, target = args, None
    else:
        target, pairs = args[0], args[1:]
    if len(pairs) % 2:
        raise FormulaError(VALUE)
    grids = [(_grid(pairs[i]), _criteria(pairs[i + 1])) for i in range(0, len(pairs), 2)]
    tg = _grid(target) if target is not None else grids[0][0]
    out = []
    for ri, row in enumerate(tg):
        for ci, v in enumerate(row):
            ok = True
            for g, pred in grids:
                try:
                    if not pred(g[ri][ci]):
                        ok = False
                        break
                except IndexError:
                    ok = False
                    break
            if ok:
                out.append(v)
    if kind == "count":
        return len(out)
    nums = [float(v) for v in out if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if kind == "avg":
        if not nums:
            raise FormulaError(DIV0)
        return sum(nums) / len(nums)
    return sum(nums)


def _text_fmt(v, fmt):
    f = _text(fmt)
    try:
        x = _num(v)
    except FormulaError:
        return _text(v)
    if "%" in f:
        dec = len(f.split(".")[1].rstrip("%")) if "." in f else 0
        return f"{x * 100:.{dec}f}%"
    if re.search(r"[dmy]", f, re.I):
        d = from_serial(x)
        out = f.lower().replace("yyyy", "%Y").replace("yy", "%y").replace("mm", "%m").replace("dd", "%d")
        return d.strftime(out)
    dec = len(f.split(".")[1]) if "." in f else 0
    s = f"{x:,.{dec}f}" if "," in f else f"{x:.{dec}f}"
    return s


def _stdev(*a, pop=False):
    n = _numbers(a)
    if len(n) < (1 if pop else 2):
        raise FormulaError(DIV0)
    return statistics.pstdev(n) if pop else statistics.stdev(n)


def _var(*a, pop=False):
    n = _numbers(a)
    if len(n) < (1 if pop else 2):
        raise FormulaError(DIV0)
    return statistics.pvariance(n) if pop else statistics.variance(n)


def _nonempty(args):
    return [v for a in args for v in _flatten(a) if v is not None and v != ""]


def _date(y, m, d):
    y, m, d = int(_num(y)), int(_num(m)), int(_num(d))
    y += (m - 1) // 12
    m = (m - 1) % 12 + 1
    base = _dt.date(y, m, 1)
    return to_serial(base) + d - 1


def _sumproduct(*arrs):
    grids = [list(_flatten(a)) for a in arrs]
    if not grids:
        return 0.0
    n = len(grids[0])
    if any(len(g) != n for g in grids):
        raise FormulaError(VALUE)
    total = 0.0
    for i in range(n):
        p = 1.0
        for g in grids:
            v = g[i]
            p *= float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0
        total += p
    return total


FUNCS = {
    "SUM": lambda *a: sum(_numbers(a)),
    "AVERAGE": lambda *a: (lambda n: sum(n) / len(n) if n else (_ for _ in ()).throw(FormulaError(DIV0)))(_numbers(a)),
    "MIN": lambda *a: min(_numbers(a), default=0.0),
    "MAX": lambda *a: max(_numbers(a), default=0.0),
    "COUNT": lambda *a: sum(1 for x in a for v in _flatten(x) if isinstance(v, (int, float)) and not isinstance(v, bool)),
    "COUNTA": lambda *a: len(_nonempty(a)),
    "COUNTBLANK": lambda *a: sum(1 for x in a for v in _flatten(x) if v is None or v == ""),
    "PRODUCT": lambda *a: math.prod(_numbers(a)),
    "MEDIAN": lambda *a: statistics.median(_numbers(a)) if _numbers(a) else (_ for _ in ()).throw(FormulaError(NUM)),
    "MODE": lambda *a: statistics.mode(_numbers(a)),
    "STDEV": lambda *a: _stdev(*a), "STDEV.S": lambda *a: _stdev(*a), "STDEVP": lambda *a: _stdev(*a, pop=True),
    "STDEV.P": lambda *a: _stdev(*a, pop=True), "VAR": lambda *a: _var(*a), "VAR.S": lambda *a: _var(*a),
    "VARP": lambda *a: _var(*a, pop=True), "VAR.P": lambda *a: _var(*a, pop=True),
    "LARGE": lambda a, k: sorted(_numbers([a]), reverse=True)[int(_num(k)) - 1],
    "SMALL": lambda a, k: sorted(_numbers([a]))[int(_num(k)) - 1],
    "RANK": lambda v, a, order=0: (sorted(_numbers([a]), reverse=not _num(order)).index(_num(v)) + 1),
    "SUMPRODUCT": _sumproduct,
    "ABS": lambda x: abs(_num(x)),
    "SQRT": lambda x: math.sqrt(_num(x)) if _num(x) >= 0 else (_ for _ in ()).throw(FormulaError(NUM)),
    "POWER": lambda x, y: math.pow(_num(x), _num(y)),
    "EXP": lambda x: math.exp(_num(x)),
    "LN": lambda x: math.log(_num(x)) if _num(x) > 0 else (_ for _ in ()).throw(FormulaError(NUM)),
    "LOG": lambda x, b=10: math.log(_num(x), _num(b)),
    "LOG10": lambda x: math.log10(_num(x)),
    "PI": lambda: math.pi,
    "INT": lambda x: float(math.floor(_num(x))),
    "TRUNC": lambda x, d=0: _round(x, d, "down"),
    "MOD": lambda x, y: (_num(x) % _num(y)) if _num(y) else (_ for _ in ()).throw(FormulaError(DIV0)),
    "ROUND": lambda x, d=0: _round(x, d),
    "ROUNDUP": lambda x, d=0: _round(x, d, "up"),
    "ROUNDDOWN": lambda x, d=0: _round(x, d, "down"),
    "CEILING": lambda x, s=1: math.ceil(_num(x) / _num(s)) * _num(s) if _num(s) else 0.0,
    "FLOOR": lambda x, s=1: math.floor(_num(x) / _num(s)) * _num(s) if _num(s) else 0.0,
    "SIGN": lambda x: float((_num(x) > 0) - (_num(x) < 0)),
    "RAND": lambda: random.random(),
    "RANDBETWEEN": lambda a, b: float(random.randint(int(_num(a)), int(_num(b)))),
    "SIN": lambda x: math.sin(_num(x)), "COS": lambda x: math.cos(_num(x)), "TAN": lambda x: math.tan(_num(x)),
    "RADIANS": lambda x: math.radians(_num(x)), "DEGREES": lambda x: math.degrees(_num(x)),
    "NOT": lambda x: not _bool(x),
    "XOR": lambda *a: sum(1 for x in a for v in _flatten(x) if v is not None and _bool(v)) % 2 == 1,
    "TRUE": lambda: True, "FALSE": lambda: False,
    "LEN": lambda s: float(len(_text(s))),
    "UPPER": lambda s: _text(s).upper(),
    "LOWER": lambda s: _text(s).lower(),
    "PROPER": lambda s: _text(s).title(),
    "TRIM": lambda s: " ".join(_text(s).split()),
    "LEFT": lambda s, n=1: _text(s)[:int(_num(n))],
    "RIGHT": lambda s, n=1: _text(s)[-int(_num(n)):] if int(_num(n)) else "",
    "MID": lambda s, start, n: _text(s)[int(_num(start)) - 1:int(_num(start)) - 1 + int(_num(n))],
    "CONCAT": lambda *a: "".join(_text(v) for x in a for v in _flatten(x)),
    "CONCATENATE": lambda *a: "".join(_text(v) for x in a for v in _flatten(x)),
    "TEXTJOIN": lambda sep, skip, *a: _text(sep).join(_text(v) for x in a for v in _flatten(x)
                                                      if not (_bool(skip) and (v is None or v == ""))),
    "SUBSTITUTE": lambda s, old, new, n=None: (_text(s).replace(_text(old), _text(new)) if n is None else
                                               _nth_replace(_text(s), _text(old), _text(new), int(_num(n)))),
    "REPLACE": lambda s, start, n, new: (lambda t, i, k: t[:i] + _text(new) + t[i + k:])(_text(s), int(_num(start)) - 1, int(_num(n))),
    "FIND": lambda sub, s, start=1: _find(_text(sub), _text(s), int(_num(start)), case=True),
    "SEARCH": lambda sub, s, start=1: _find(_text(sub), _text(s), int(_num(start)), case=False),
    "REPT": lambda s, n: _text(s) * int(_num(n)),
    "EXACT": lambda a, b: _text(a) == _text(b),
    "VALUE": lambda s: _num(s),
    "TEXT": _text_fmt,
    "CHAR": lambda n: chr(int(_num(n))),
    "CODE": lambda s: float(ord(_text(s)[0])) if _text(s) else (_ for _ in ()).throw(FormulaError(VALUE)),
    "TODAY": lambda: to_serial(_dt.date.today()),
    "NOW": lambda: to_serial(_dt.datetime.now()),
    "DATE": _date,
    "YEAR": lambda v: float(from_serial(_num(v)).year),
    "MONTH": lambda v: float(from_serial(_num(v)).month),
    "DAY": lambda v: float(from_serial(_num(v)).day),
    "WEEKDAY": lambda v, t=1: float((from_serial(_num(v)).isoweekday() % 7) + 1 if int(_num(t)) == 1
                                    else from_serial(_num(v)).isoweekday()),
    "DAYS": lambda a, b: _num(a) - _num(b),
    "SUMIF": lambda r, c, s=None: _if_agg(r, c, s, "sum"),
    "COUNTIF": lambda r, c: _if_agg(r, c, None, "count"),
    "AVERAGEIF": lambda r, c, s=None: _if_agg(r, c, s, "avg"),
    "SUMIFS": lambda *a: _ifs_agg("sum", *a),
    "COUNTIFS": lambda *a: _ifs_agg("count", *a),
    "AVERAGEIFS": lambda *a: _ifs_agg("avg", *a),
    "VLOOKUP": lambda k, t, c, a=True: _vlookup(k, t, c, a),
    "HLOOKUP": lambda k, t, c, a=True: _vlookup(k, t, c, a, horizontal=True),
    "XLOOKUP": lambda k, look, ret, nf=None: _xlookup(k, look, ret, nf),
    "MATCH": _match,
    "INDEX": _index,
    "ROWS": lambda a: float(len(_grid(a))),
    "COLUMNS": lambda a: float(len(_grid(a)[0])),
    "ISBLANK": lambda v: v is None or v == "",
    "ISNUMBER": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "ISTEXT": lambda v: isinstance(v, str) and not isinstance(v, ErrorValue),
    "ISERROR": lambda v: isinstance(v, ErrorValue),
    "ISERR": lambda v: isinstance(v, ErrorValue) and v != NA,
    "ISNA": lambda v: v == NA,
    "ISEVEN": lambda v: int(_num(v)) % 2 == 0,
    "ISODD": lambda v: int(_num(v)) % 2 == 1,
    "NA": lambda: NA,
}


def _nth_replace(s, old, new, n):
    idx = -1
    for _ in range(n):
        idx = s.find(old, idx + 1)
        if idx < 0:
            return s
    return s[:idx] + new + s[idx + len(old):]


def _find(sub, s, start, case):
    hay, needle = (s, sub) if case else (s.lower(), sub.lower())
    i = hay.find(needle, start - 1)
    if i < 0:
        raise FormulaError(VALUE)
    return float(i + 1)


def _xlookup(key, look, ret, not_found=None):
    keys = list(_flatten(look))
    vals = list(_flatten(ret))
    for i, v in enumerate(keys):
        if (isinstance(v, (int, float)) and isinstance(key, (int, float)) and float(v) == float(key)) or \
                _text(v).lower() == _text(key).lower():
            return vals[i] if i < len(vals) else NA
    if not_found is not None:
        return not_found
    raise FormulaError(NA)


FUNCTION_NAMES = sorted(set(FUNCS) | {"IF", "IFERROR", "IFNA", "IFS", "CHOOSE", "AND", "OR"})
