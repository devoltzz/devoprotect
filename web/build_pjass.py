# Builds pjass, the JASS checker, from its source (natively for Linux, or as WebAssembly).
import hashlib
import json
import os
import shutil
import subprocess
import sys

UNITS = ('misc.c', 'hashtable.c', 'paramlist.c', 'funcdecl.c', 'typeandname.c', 'blocks.c', 'tree.c', 'sstrhash.c',
         'main.c', 'token.yy.c', 'grammar.tab.c')
STACK = 8 << 20
ANCHOR = '#elif defined(__linux__) || defined(__CYGWIN__)'
WASI_MALLOC = ('#elif defined(__wasi__)\n    void * _aligned_malloc(size_t size, size_t alignment){\n'
               '        return aligned_alloc(alignment, size);\n    }\n')

EDIT_HEAD = 'static int editdistance(const char *s, const char *t, int cutoff){\n'
EDIT_TAIL = 'void getsuggestions('
EDIT_DISTANCE = """static int editdistance(const char *s, const char *t, int cutoff){
    if(!strcmp(s, t)) return 0;

    int a = strlen(s);
    int b = strlen(t);

    if(a==0) return b;
    if(b==0) return a;

    if(abs(a-b) > cutoff){
        return cutoff + 1;
    }

    int small[3][128];
    int *big = NULL;
    int *v[3];
    int i;
    if(b + 1 > 128){
        big = malloc(sizeof(int) * 3 * (size_t)(b+1));
    }
    for(i = 0; i != 3; i++) {
        v[i] = big ? big + i * (b+1) : small[i];
    }

    for(i = 0; i != b+1; i++){
        v[0][i] = i;
    }

    /* a cell more than `cutoff` off the diagonal is past the cutoff: only the band is computed, the cells at its edges
       hold cutoff + 1. Two rows in a row with nothing within the cutoff: no later cell can be (a swap reads two back) */
    int far = cutoff + 1;
    int last = 0;
    int d = far;
    int *pp = v[2], *p = v[0], *c = v[1];
    for(i = 0; i != a; i++){
        int lo = i - cutoff > 0 ? i - cutoff : 0;
        int hi = i + cutoff < b - 1 ? i + cutoff : b - 1;
        int best = far;
        int j;
        c[0] = i + 1;
        if(lo > 0) c[lo] = far;
        else best = c[0];
        for(j = lo; j <= hi; j++){
            int cost = (s[i] == t[j]) ? 0 : 1;
            int x = p[j] + cost;
            int y = (j == i + cutoff ? far : p[j+1]) + 1;
            if(y < x) x = y;
            y = c[j] + 1;
            if(y < x) x = y;
            if(i > 0 && j > 0 && s[i] == t[j-1] && s[i-1] == t[j]){
                y = pp[j-1] + cost;
                if(y < x) x = y;
            }
            c[j+1] = x;
            if(x < best) best = x;
        }
        if(best > cutoff && last > cutoff){
            if(big) free(big);
            return far;
        }
        last = best;
        int *t3 = pp; pp = p; p = c; c = t3;
    }
    d = p[b];
    if(big) free(big);
    return d;
}

/* the length and the set of characters of each name of a table that only grows (functions, globals), beside its buckets:
   most candidates are refused here without touching their string */
struct namekey {const char *name; uint32_t chars; uint32_t len;};

static uint32_t charset(const char *s){
    uint32_t m = 0;
    for(; *s; s++) m |= (uint32_t)1 << ((unsigned char)*s & 31);
    return m;
}

static struct namekey *namekeys(struct hashtable *ht){
    static struct {struct namekey *keys; size_t size;} kept[2];
    int k = ht == &functions ? 0 : ht == &globals ? 1 : -1;
    if(k < 0) return NULL;
    if(kept[k].size != ht->size){
        free(kept[k].keys);
        kept[k].keys = calloc(ht->size, sizeof(struct namekey));
        kept[k].size = kept[k].keys ? ht->size : 0;
    }
    return kept[k].keys;
}

/* true: the distance is past the cutoff for sure (an edit changes the length by one and the set by two at most) */
static bool toofar(struct namekey *key, const char *name, int len, uint32_t chars, int cutoff){
    if(key->name != name){
        key->name = name;
        key->len = strlen(name);
        key->chars = charset(name);
    }
    return abs((int)key->len - len) > cutoff || __builtin_popcount(key->chars ^ chars) > 2 * cutoff;
}

"""
LOOP_HEAD = '        size_t x;\n        for(x = 0; x != ht->size; x++){\n            if(ht->bucket[x].name){\n'
LOOP_FAST = (
    '        size_t x;\n        struct namekey *keys = namekeys(ht);\n        uint32_t chars = charset(name);\n'
    '        for(x = 0; x != ht->size; x++){\n            if(ht->bucket[x].name && '
    '!(keys && toofar(&keys[x], ht->bucket[x].name, len, chars, cutoff))){\n'
)


def run(cmd, cwd):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors='replace')
    if r.returncode:
        raise SystemExit('build_pjass: %s failed (%d)\n%s%s' % (' '.join(cmd), r.returncode, r.stdout, r.stderr))
    return r.stdout + r.stderr


def source_commit(src):
    r = subprocess.run(['git', '-c', 'safe.directory=*', 'rev-parse', '--short', 'HEAD'], cwd=src, capture_output=True,
                       text=True)
    return r.stdout.strip() or 'unknown'


def build(src, out, flex='flex', bison='bison', native=False, windows=False):
    if not os.path.isfile(os.path.join(src, 'grammar.y')):
        raise SystemExit('build_pjass: no pjass source in %s (git clone https://github.com/lep/pjass)' % src)
    work = os.path.join(out, '_build')
    if os.path.isdir(work):
        shutil.rmtree(work)
    shutil.copytree(src, work, ignore=shutil.ignore_patterns('.git', 'tests', 'msvc'))
    p = os.path.join(work, 'typeandname.c')
    with open(p, encoding='utf-8', newline='') as f:
        text = f.read()
    if text.count(ANCHOR) != 1:
        raise SystemExit('build_pjass: typeandname.c changed (no %r)' % ANCHOR)
    with open(p, 'w', encoding='utf-8', newline='') as f:
        f.write(text.replace(ANCHOR, WASI_MALLOC + ANCHOR))
    p = os.path.join(work, 'misc.c')
    with open(p, encoding='utf-8', newline='') as f:
        text = f.read().replace('\r\n', '\n')
    i, j = text.find(EDIT_HEAD), text.find(EDIT_TAIL)
    if i < 0 or j < i or text[j:].count(LOOP_HEAD) != 1:
        raise SystemExit('build_pjass: misc.c changed (no %r)' % EDIT_HEAD)
    with open(p, 'w', encoding='utf-8', newline='') as f:
        f.write(text[:i] + EDIT_DISTANCE + text[j:].replace(LOOP_HEAD, LOOP_FAST))
    run([bison, '-d', 'grammar.y'], work)
    run([flex, 'token.l'], work)
    commit = source_commit(src)
    with open(os.path.join(work, 'amalgamation.c'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(''.join('#include "%s"\n' % u for u in UNITS))
    os.makedirs(out, exist_ok=True)
    if windows:
        exe = os.path.join(out, 'pjass.exe')
        run([sys.executable, '-m', 'ziglang', 'cc', '-target', 'x86_64-windows-gnu', '-O2', '-s', '-w',
             '-DPJASS_AMALGATION', '-DVERSIONSTR="git-%s"' % commit, '-Wl,--stack,%d' % STACK, '-o', exe,
             'amalgamation.c'], work)
        with open(exe, 'rb') as f:
            data = f.read()
        shutil.rmtree(work, ignore_errors=True)
        return {'commit': commit, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    wasm = os.path.join(out, 'pjass.wasm')
    run([sys.executable, '-m', 'ziglang', 'cc', '-target', 'wasm32-wasi', '-O2', '-s', '-w', '-DPJASS_AMALGATION',
         '-DVERSIONSTR="git-%s-wasm"' % commit, '-Wl,-z,stack-size=%d' % STACK, '-o', wasm, 'amalgamation.c'], work)
    if native:
        run([sys.executable, '-m', 'ziglang', 'cc', '-target', 'x86_64-linux-musl', '-static', '-O2', '-s', '-w',
             '-DPJASS_AMALGATION', '-DVERSIONSTR="git-%s-linux"' % commit, '-o', os.path.join(out, 'pjass'),
             'amalgamation.c'], work)
    with open(wasm, 'rb') as f:
        data = f.read()
    info = {'commit': commit, 'zig': run([sys.executable, '-m', 'ziglang', 'version'], work).strip(),
            'flex': run([flex, '--version'], work).strip().split()[-1],
            'bison': run([bison, '--version'], work).splitlines()[0].split()[-1],
            'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    with open(os.path.join(out, 'pjass.json'), 'w', encoding='utf-8', newline='\n') as f:
        json.dump(info, f, indent=1)
    shutil.rmtree(work, ignore_errors=True)
    return info


USAGE = ('usage: python web/build_pjass.py --src=<pjass source> --out=<folder> [--flex=flex] [--bison=bison] '
         '[--native] [--windows]')


def main(argv):
    op = dict((a[2:].split('=', 1) + [''])[:2] for a in argv if a.startswith('--'))
    if not op.get('src') or not op.get('out'):
        print(USAGE)
        return 2
    info = build(os.path.abspath(op['src']), os.path.abspath(op['out']), op.get('flex') or 'flex',
                 op.get('bison') or 'bison', 'native' in op, 'windows' in op)
    if 'windows' in op:
        print('pjass %s -> %s (%d bytes)' % (info['commit'], os.path.join(op['out'], 'pjass.exe'), info['bytes']))
        return 0
    print('pjass %s -> %s (%d bytes, zig %s, flex %s, bison %s)' % (info['commit'], op['out'], info['bytes'],
                                                                    info['zig'], info['flex'], info['bison']))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
