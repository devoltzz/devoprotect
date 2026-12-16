# The regular expressions of Python, faster over a whole script, with the same matches.
import re as _re


_IDENT = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_')
_QUANT = frozenset('*+?{')
_ASSERTION = _re.compile(r'\\b|\(\?<!(?:\[(?:\\.|[^\]\\])+\]|\\w)\)')
_FLAGS = _re.compile(r'\(\?([ims]+)\)')
_SHORT = 4096
_MIN_WORD = 5


def _class_end(p, i):
    i += 1
    if p[i:i + 1] == '^':
        i += 1
    if p[i:i + 1] == ']':
        i += 1
    while p[i] != ']':
        i += 2 if p[i] == '\\' else 1
    return i + 1


def _closing(p, i):
    level = 0
    while i < len(p):
        c = p[i]
        if c == '\\':
            i += 2
            continue
        if c == '[':
            i = _class_end(p, i)
            continue
        if c == '(':
            level += 1
        elif c == ')':
            level -= 1
            if not level:
                return i
        i += 1
    raise ValueError(p)


def _alternatives(p):
    out, first, i = [], 0, 0
    while i < len(p):
        c = p[i]
        if c == '\\':
            i += 2
        elif c == '[':
            i = _class_end(p, i)
        elif c == '(':
            i = _closing(p, i) + 1
        elif c == '|':
            out.append(p[first:i])
            i += 1
            first = i
        else:
            i += 1
    out.append(p[first:])
    return out


def _literal_end(p):
    k = 0
    while k < len(p) and p[k] in _IDENT:
        k += 1
    if k < len(p) and p[k] in _QUANT:
        k -= 1
    return k


def _guarded(p, guard):
    m = _ASSERTION.match(p)
    if m and not guard:
        return _guarded(p[m.end():], m.group(0))
    if p[:1] == '(' and (p[1:2] != '?' or p[1:3] == '?:'):
        end = _closing(p, 0)
        if p[end + 1:end + 2] in _QUANT:
            return None
        head = 3 if p[1:3] == '?:' else 1
        inner = [_guarded(x, guard) for x in _alternatives(p[head:end])]
        if None in inner:
            return None
        return p[:head] + '|'.join(inner) + p[end:]
    if not guard:
        return p
    k = _literal_end(p)
    if k < 2:
        return None
    word = p[:k]
    return '%s(?<=%s%s)%s' % (word, guard, word, p[k:])


def rewrite(pattern):
    m = _FLAGS.match(pattern)
    head = m.group(0) if m else ''
    if 'i' in head:
        return None
    body = pattern[len(head):]
    if '\\b' not in body and '(?<!' not in body:
        return None
    out = [_guarded(x, '') for x in _alternatives(body)]
    if None in out:
        return None
    new = head + '|'.join(out)
    return new if new != pattern else None


def _class_breaks(items):
    negated = has = False
    for op, arg in items:
        name = str(op)
        if name == 'NEGATE':
            negated = True
        elif name == 'LITERAL':
            has = has or arg == 10
        elif name == 'RANGE':
            has = has or arg[0] <= 10 <= arg[1]
        elif name == 'CATEGORY' and str(arg) in ('CATEGORY_SPACE', 'CATEGORY_NOT_WORD', 'CATEGORY_NOT_DIGIT'):
            has = True
        elif name != 'CATEGORY' or str(arg) not in ('CATEGORY_WORD', 'CATEGORY_DIGIT', 'CATEGORY_NOT_SPACE'):
            return True
    return has != negated


def _breaks(tree):
    for op, arg in tree:
        name = str(op)
        if name == 'LITERAL':
            bad = arg == 10
        elif name in ('AT', 'ASSERT', 'ASSERT_NOT'):
            bad = False
        elif name == 'IN':
            bad = _class_breaks(arg)
        elif name in ('MAX_REPEAT', 'MIN_REPEAT', 'POSSESSIVE_REPEAT'):
            bad = _breaks(arg[2])
        elif name == 'SUBPATTERN':
            bad = bool(arg[1] or arg[2]) or _breaks(arg[3])
        elif name == 'BRANCH':
            bad = any(_breaks(x) for x in arg[1])
        else:
            bad = True
        if bad:
            return True
    return False


def _fixed_word(tree):
    best = run = ''
    for node in tree:
        name = str(node[0])
        if name == 'LITERAL' and node[1] != 10:
            run += chr(node[1])
            continue
        best, run = max(best, run, key=len), ''
        if _breaks([node]):
            break
    best = max(best, run, key=len)
    return best if len(best) >= _MIN_WORD else None


class LineRegex(object):
    __slots__ = ('_rx', '_nl', '_word', 'match', 'fullmatch', 'pattern', 'flags', 'groups', 'groupindex')

    def __init__(self, rx, nl, word):
        self._rx, self._nl, self._word = rx, nl, word
        self.match, self.fullmatch = rx.match, rx.fullmatch
        self.pattern, self.flags, self.groups, self.groupindex = rx.pattern, rx.flags, rx.groups, rx.groupindex

    def search(self, text, pos=0, endpos=None):
        if endpos is not None or pos < 0:
            return self._rx.search(text, pos, len(text) if endpos is None else endpos)
        match, word = self.match, self._word
        if word is None:
            if pos == 0:
                m = match(text)
                if m:
                    return m
            c = self._nl.search(text, pos - 1 if pos else 0)
            return match(text, c.start() + 1) if c else None
        find = text.find
        line = pos if pos == 0 or text[pos - 1:pos] == '\n' else find('\n', pos) + 1
        if not line and pos:
            return None
        hit = find(word, line)
        while hit >= 0:
            m = match(text, text.rfind('\n', line, hit) + 1 or line)
            if m:
                return m
            line = find('\n', hit) + 1
            if not line:
                return None
            hit = find(word, line)
        return None

    def finditer(self, text, pos=0, endpos=None):
        if endpos is not None or pos < 0:
            return self._rx.finditer(text, pos, len(text) if endpos is None else endpos)
        return self._iterate(text, pos)

    def _iterate(self, text, pos):
        search = self.search
        m = search(text, pos)
        while m is not None:
            yield m
            m = search(text, m.end())

    def findall(self, text, pos=0, endpos=None):
        found = self.finditer(text, pos, endpos)
        if self.groups == 0:
            return [m.group() for m in found]
        if self.groups == 1:
            return [m.group(1) or '' for m in found]
        return [m.groups('') for m in found]

    def sub(self, repl, text, count=0):
        return self.subn(repl, text, count)[0]

    def subn(self, repl, text, count=0):
        call = callable(repl)
        plain = not call and '\\' not in repl
        parts, pos, n = [], 0, 0
        for m in self._iterate(text, 0):
            parts.append(text[pos:m.start()])
            parts.append(repl(m) if call else repl if plain else m.expand(repl))
            pos = m.end()
            n += 1
            if n == count:
                break
        if not n:
            return text, 0
        parts.append(text[pos:])
        return ''.join(parts), n

    def split(self, text, maxsplit=0):
        return self._rx.split(text, maxsplit)


def _tree(pattern, flags):
    try:
        from re import _parser
    except ImportError:
        import sre_parse as _parser
    return _parser.parse(pattern, int(flags))


def _line_regex(pattern, flags, plain):
    m = _FLAGS.match(pattern)
    body = pattern[m.end():] if m else pattern
    real = plain.flags
    if not body.startswith('^') or not real & _re.M or real & (_re.I | _re.X | _re.A):
        return None
    if len(_alternatives(body)) != 1:
        return None
    try:
        tree = _tree(pattern, flags)
        if not tree.getwidth()[0]:
            return None
        word = _fixed_word(list(tree)[1:])
    except (AttributeError, ImportError, TypeError):
        return None
    return LineRegex(plain, _re.compile('\n' + body[1:], real & ~_re.U), word)


_KEPT = {}


def compile(pattern, flags=0):
    if not isinstance(pattern, str):
        return pattern if isinstance(pattern, LineRegex) else _re.compile(pattern, flags)
    key = (pattern, int(flags))
    out = _KEPT.get(key)
    if out is None:
        out = _re.compile(pattern, flags)
        if not out.flags & (_re.I | _re.X):
            fast = _line_regex(pattern, flags, out)
            new = None if fast else rewrite(pattern)
            out = fast or (_re.compile(new, flags) if new else out)
        if len(_KEPT) >= 2048:
            _KEPT.clear()
        _KEPT[key] = out
    return out


def _pick(pattern, text, flags):
    if isinstance(pattern, str) and len(text) >= _SHORT:
        return compile(pattern, flags)
    return pattern if isinstance(pattern, LineRegex) else _re.compile(pattern, flags)


def search(pattern, string, flags=0):
    return _pick(pattern, string, flags).search(string)


def finditer(pattern, string, flags=0):
    return _pick(pattern, string, flags).finditer(string)


match = _re.match
escape = _re.escape
def __getattr__(name):
    return getattr(_re, name)
