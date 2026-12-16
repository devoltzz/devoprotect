# Runs pjass, the JASS syntax checker, over a script and the game scripts.
import copy
import hashlib
import os
import re
import subprocess
import sys
import time


PJASS_NAME = 'pjass' if sys.platform.startswith('linux') else 'pjass.exe'
PJASS_NEXT_TO_MODULE = os.path.join(os.path.dirname(os.path.abspath(__file__)), PJASS_NAME)
PJASS_BUILT_HERE = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'cache', 'pjass',
                                                 'pjass.exe'))
PJASS_DEFAULT = PJASS_NEXT_TO_MODULE if os.path.isfile(PJASS_NEXT_TO_MODULE) else PJASS_BUILT_HERE if os.path.isfile(
    PJASS_BUILT_HERE) else os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), '..', '..', 'terceiros', 'ffmpeg', 'bin', 'pjass.exe'))
REF_30 = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ref', '3.0'))


def exe(pjass=None):
    return pjass or os.environ.get('PJASS') or PJASS_DEFAULT


def default_ref(root=None):
    return REF_30


_PREPARED = {}
IDLE_NS = 3 * 10 ** 9


def _prepared(origin):
    try:
        st = os.stat(origin)
    except OSError:
        return None
    if not os.path.isfile(origin):
        return None
    hash_key = (os.path.normcase(os.path.abspath(origin)), st.st_size, st.st_mtime_ns)
    done = _PREPARED.get(hash_key)
    if done is not None:
        return done
    with open(origin, 'rb') as f:
        txt = f.read()
    if txt.startswith(b'\xef\xbb\xbf'):
        txt = txt[3:]
    txt = txt.replace(b'\r\n', b'\n').replace(b'\r', b'\n')
    done = (txt, hashlib.sha1(txt).hexdigest())
    if len(txt) <= (8 << 20) and time.time_ns() - st.st_mtime_ns > IDLE_NS:
        if len(_PREPARED) >= 8:
            _PREPARED.pop(next(iter(_PREPARED)))
        _PREPARED[hash_key] = done
    return done


def _prepare_copy(origin, fname, tmp):
    done = _prepared(origin)
    if done is None:
        return None, 0, None
    txt, sha = done
    if not os.path.isdir(tmp):
        os.makedirs(tmp)
    dst = os.path.join(tmp, fname)
    with open(dst, 'wb') as f:
        f.write(txt)
    return dst, txt.count(b'\n') + 1, sha


def _opt(argv, fname, default_value=None):
    for a in argv:
        if a.startswith('--' + fname + '='):
            return a[len(fname) + 3:]
    return default_value


RX_WHERE = re.compile(r'^(?:[A-Za-z]:)?[^:]*:\d+:')
RX_TOTAL = re.compile(r'(?:failed with|Parse failed:) (\d+) errors?')


MAX_TIME = 600


def _relative_paths(paths, tmp):
    if tmp:
        paths = [os.path.relpath(c, tmp) if os.path.dirname(os.path.abspath(c)) == os.path.abspath(tmp) else c
                 for c in paths]
    return list(paths)


def compiles(paths, pjass=None, tmp=None, _shas=None):
    paths = _relative_paths(paths, tmp)
    hash_key = _cache_key(paths, pjass, tmp, _shas)
    if hash_key is not None and hash_key in _CACHE:
        return copy.deepcopy(_CACHE[hash_key])
    res = _execute_once(paths, pjass, tmp)
    _guard(hash_key, res)
    return res


def _execute_once(paths, pjass, tmp):
    try:
        r = subprocess.run([exe(pjass)] + list(paths), capture_output=True, text=True, errors='replace', cwd=tmp,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=MAX_TIME)
    except subprocess.TimeoutExpired:
        raise TimeoutError('pjass: no answer in %d s' % MAX_TIME)
    out = (r.stdout or '') + (r.stderr or '')
    line_list = [lx for lx in out.splitlines() if lx.strip()]
    warnings = [lx for lx in line_list if 'warning' in lx.lower() and not (RX_WHERE.match(lx) or RX_TOTAL.search(lx))]
    seen_warnings = set(warnings)
    error_list = [lx for lx in line_list if lx not in seen_warnings and
                  (RX_WHERE.match(lx) or RX_TOTAL.search(lx) or re.search(r'\b(error|Error)\b', lx))]
    seen_errors = set(error_list)
    others = [lx for lx in line_list if lx not in seen_errors and lx not in seen_warnings]
    totals = [int(m.group(1)) for m in (RX_TOTAL.search(lx) for lx in line_list) if m]
    for lx in line_list:
        m = re.search(r'(\d+) errors? ignored', lx)
        if m and int(m.group(1)) > 0:
            error_list.append(
                '%s error(s) IGNORED by the pragma //# +nosemanticerror: the game does not know the pragma and refuses'
                'the script (step 0d, typecast.py, rewrites the functions)' % m.group(1)
            )
    return {
        'rc': r.returncode,
        'line_list': line_list,
        'error_list': error_list,
        'warnings': warnings,
        'others': others,
        'total': max(totals) if totals else None,
    }


def _guard(hash_key, res):
    if hash_key is not None:
        if len(_CACHE) >= 16:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[hash_key] = copy.deepcopy(res)


_CACHE = {}


def _cache_key(paths, pjass, tmp, shas=None):
    pieces = [exe(pjass)]
    for i, c in enumerate(paths):
        if shas is not None and shas[i] is not None:
            pieces.append((c, shas[i]))
            continue
        p = c if os.path.isabs(c) or not tmp else os.path.join(tmp, c)
        try:
            with open(p, 'rb') as f:
                pieces.append((c, hashlib.sha1(f.read()).hexdigest()))
        except OSError:
            return None
    return tuple(pieces)


def main(argv=None, root=None, ref=None, pjass=None, tmp=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    root = _opt(argv, 'root', root)
    ref = _opt(argv, 'ref', ref)
    pjass = _opt(argv, 'pjass', pjass)
    tmp = _opt(argv, 'tmp', tmp)
    if root is None:
        needs_work = [('ref', ref), ('tmp', tmp), ('j', _opt(argv, 'j'))]
        if '--conjunto' in argv:
            needs_work.append(('blizzard', _opt(argv, 'blizzard')))
        missing_items = [n for n, v in needs_work if v is None]
        if missing_items:
            print(__doc__)
            print('MISSING --raiz=<project> (or %s)' % ' '.join('--%s=' % n for n in missing_items))
            return 2
    if ref is None:
        ref = default_ref(root)
    if tmp is None:
        tmp = os.path.join(root, 'port', 'out', '_pjass')
    tmp = os.path.abspath(tmp)

    blizz_src = _opt(argv, 'blizzard')
    if not blizz_src:
        blizz_src = (os.path.join(root, 'scripts', 'blizzard.j') if '--conjunto' in argv
                     else os.path.join(ref, 'blizzard.j'))
    map_src = _opt(argv, 'j')
    if not map_src:
        map_src = os.path.join(root, 'scripts', 'war3map.j')
    sources = [
        (os.path.join(ref, 'common.j'), 'common.j'),
        (blizz_src, 'blizzard.j'),
        (map_src, 'war3map.j'),
    ]
    if '--conjunto' in argv and os.path.isfile(map_src):
        with open(map_src, 'rb') as fh:
            if b'//@@CAMADA_INLINE_' in fh.read():
                print('*** WARNING: %s ALREADY has the layer INSIDE (markers //@@CAMADA_INLINE_*).' % map_src)
                print('*** The G1 gate (--conjunto, with OUR blizzard.j) is against the PRE-injection:')
                print('***   --j=port/out/war3map_pre_injecao.j')
                print(
                    '*** G2 (the one that decides) is this file with the blizzard.j OF THE GAME (without --conjunto).'
                )
    paths, shas = [], []
    tally = {}
    for orig, fname in sources:
        dst, n, sha = _prepare_copy(orig, fname, tmp)
        if dst is None:
            print('MISSING: %s' % orig)
            return 2
        paths.append(dst)
        shas.append(sha)
        tally[fname] = (orig, n)
        print('%-11s %8d lines  %s' % (fname, n, orig))

    res = compiles(paths, pjass=pjass, tmp=tmp, _shas=shas)

    def traduz(lx):
        m = re.match(r'^([^()]+)\((\d+)\):\s*(.*)$', lx) or re.match(r'^((?:[A-Za-z]:)?[^:]*):(\d+):\s*(.*)$', lx)
        if not m:
            return lx
        file_, txt_ln, msg = m.group(1), int(m.group(2)), m.group(3)
        base = os.path.basename(file_)
        if base in tally:
            return '%s:%d (de %d): %s' % (base, txt_ln, tally[base][1], msg)
        return lx

    line_list, error_list, warnings, others = res['line_list'], res['error_list'], res['warnings'], res['others']
    print('\n---- pjass exit %d ----' % res['rc'])
    print('output lines: %d   errors: %d   warnings: %d   others: %d'
          % (len(line_list), len(error_list), len(warnings), len(others)))
    if others:
        print('\n-- summary --')
        for lx in others[-12:]:
            print('  ' + traduz(lx))
    if error_list:
        print('\n-- ERRORS (%d) --' % len(error_list))
        for lx in error_list:
            print('  ' + traduz(lx))
    if warnings:
        print('\n-- WARNINGS (first 60) --')
        for lx in warnings[:60]:
            print('  ' + traduz(lx))
    return 0 if (res['rc'] == 0 and not warnings and not error_list) else 1


if __name__ == '__main__':
    sys.exit(main())
