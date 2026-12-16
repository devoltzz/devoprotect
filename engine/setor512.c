// The sector codec in C, over zopfli and zlib-ng.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#ifndef S512_QUICK_ONLY
#  include "zlib.h"
#  include "zopfli.h"
#endif

#if defined(__wasm__)
#  define S512_EXPORT(name) __attribute__((export_name(name)))
#elif defined(_WIN32)
#  define S512_EXPORT(name) __declspec(dllexport)
#else
#  define S512_EXPORT(name) __attribute__((visibility("default")))
#endif

#ifndef S512_QUICK_ONLY
static long codifica(const uint8_t *s, size_t L, int margem, int modo, uint8_t *out, uint8_t *z, size_t zcap) {
  uLongf zl = (uLongf)zcap;
  const uint8_t *melhor;
  size_t ml;
  unsigned char *zo = 0;
  size_t zol = 0;
  if (compress2(z, &zl, s, (uLong)L, 9) != Z_OK) return -1;
  melhor = z;
  ml = zl;
  if (modo != 1 && (margem < 0 || 1 + ml < L + (size_t)margem)) {
    ZopfliOptions o;
    ZopfliInitOptions(&o);
    o.numiterations = modo == 2 ? 3 : 15;
    o.blocksplitting = 0;
    ZopfliCompress(&o, ZOPFLI_FORMAT_ZLIB, s, L, &zo, &zol);
    if (zo && zol < ml) {
      melhor = zo;
      ml = zol;
    }
  }
  if (1 + ml < L) {
    out[0] = 0x02;
    memcpy(out + 1, melhor, ml);
    ml += 1;
  } else {
    memcpy(out, s, L);
    ml = L;
  }
  free(zo);
  return (long)ml;
}
#endif

#define Q_WIN 32768u
#define Q_SEG 131072u
#define Q_DEPTH 128
#define Q_STOP 12
#define Q_PASSES 4
#define Q_CHUNK 512
#define Q_MAXCHUNKS (Q_SEG / Q_CHUNK + 1)
#define Q_ONE 256
#define Q_NIL 0xFFFFFFFFu

#define Q_LIT 0x80000000u
#define Q_LEN(t) ((t) & 511u)
#define Q_DSYM(t) (((t) >> 9) & 31u)
#define Q_DIST(t) ((((t) >> 14) & 32767u) + 1)

typedef struct { uint32_t ll[288], d[32]; } QHist;
typedef struct {
  int32_t lit[256], len[260], dist[32];
} QCost;
typedef struct { uint32_t n; uint32_t tok0; uint32_t pos0; } QBlock;
typedef struct {
  uint8_t ll[288], d[32];
  uint16_t llc[288], dc[32];
  uint8_t cl[320 + 16], clx[320 + 16];
  int ncl, hlit, hdist, hclen;
  uint8_t cll[19];
  uint16_t clc[19];
  int type;
  uint64_t bits;
} QCode;

typedef struct {
  uint32_t head4[65536], head3[32768], node[2 * Q_WIN];
  uint32_t mstart[Q_SEG + 1];
  int32_t cost[Q_SEG + 260];
  uint32_t step[Q_SEG + 1];
  uint32_t tok[Q_SEG], best[Q_SEG];
  QBlock blk[Q_MAXCHUNKS], bestblk[Q_MAXCHUNKS];
  QCost costs[Q_MAXCHUNKS];
  QHist hist[Q_MAXCHUNKS], merged[Q_MAXCHUNKS];
  uint32_t *match;
  size_t matchcap;
  int sh3, sh4;
} QWork;

static uint8_t q_lensym[260], q_lenx[29], q_dsym[512], q_dx[30];
static uint16_t q_lenb[29], q_dbase[30];
static int32_t q_log[4097];
static int q_ready = 0;

static int32_t q_log_int(uint32_t x) {
  int e = 31 - __builtin_clz(x), k;
  uint64_t m = ((uint64_t)x << 31) >> e;
  int32_t r = e;
  for (k = 0; k < 8; k++) {
    m = (m * m) >> 31;
    r <<= 1;
    if (m >> 32) {
      m >>= 1;
      r |= 1;
    }
  }
  return r;
}

static void q_init(void) {
  int i, k, b;
  if (__atomic_load_n(&q_ready, __ATOMIC_ACQUIRE)) return;
  for (i = 0, b = 3; i < 28; i++) {
    q_lenx[i] = (uint8_t)(i < 8 ? 0 : (i >> 2) - 1);
    q_lenb[i] = (uint16_t)b;
    for (k = 0; k < 1 << q_lenx[i]; k++, b++) if (b < 259) q_lensym[b] = (uint8_t)i;
  }
  q_lenx[28] = 0;
  q_lenb[28] = 258;
  q_lensym[258] = 28;
  for (i = 0, b = 1; i < 30; i++) {
    q_dx[i] = (uint8_t)(i < 4 ? 0 : (i >> 1) - 1);
    q_dbase[i] = (uint16_t)b;
    for (k = 0; k < 1 << q_dx[i]; k++, b++) {
      if (b <= 256) q_dsym[b - 1] = (uint8_t)i;
      else q_dsym[256 + ((b - 1) >> 7)] = (uint8_t)i;
    }
  }
  q_log[0] = 0;
  for (i = 1; i <= 4096; i++) q_log[i] = q_log_int((uint32_t)i);
  __atomic_store_n(&q_ready, 1, __ATOMIC_RELEASE);
}

static inline int32_t q_lg(uint32_t x) { return x <= 4096 ? q_log[x] : q_log_int(x); }
static inline uint32_t q_ds(uint32_t d) { return d <= 256 ? q_dsym[d - 1] : q_dsym[256 + ((d - 1) >> 7)]; }
static inline uint32_t q_rd32(const uint8_t *p) { uint32_t v; memcpy(&v, p, 4); return v; }
static inline uint64_t q_rd64(const uint8_t *p) { uint64_t v; memcpy(&v, p, 8); return v; }

static inline uint32_t q_common(const uint8_t *a, const uint8_t *b, uint32_t n, uint32_t max) {
  while (n + 8 <= max) {
    uint64_t x = q_rd64(a + n) ^ q_rd64(b + n);
    if (x) return n + ((uint32_t)__builtin_ctzll(x) >> 3);
    n += 8;
  }
  while (n < max && a[n] == b[n]) n++;
  return n;
}

static uint32_t *q_find(QWork *w, const uint8_t *in, uint32_t i, uint32_t n, uint32_t *m) {
  uint32_t max = n - i < 258 ? n - i : 258, best = 2, h, cur, ll = 0, lr = 0, *pl, *pr;
  const uint8_t *s = in + i;
  int depth = Q_DEPTH;
  if (max < 4) {
    if (max == 3) {
      h = ((q_rd32(s - 1) >> 8) * 506832829u) >> w->sh3;
      cur = w->head3[h];
      if (cur != Q_NIL && i - cur <= Q_WIN && q_common(s, in + cur, 0, 3) == 3)
        *m++ = 3 | q_ds(i - cur) << 9 | (i - cur - 1) << 14;
    }
    return m;
  }
  h = ((q_rd32(s) << 8 >> 8) * 506832829u) >> w->sh3;
  cur = w->head3[h];
  w->head3[h] = i;
  if (cur != Q_NIL && i - cur <= Q_WIN && !((q_rd32(s) ^ q_rd32(in + cur)) & 0xFFFFFFu)) {
    *m++ = 3 | q_ds(i - cur) << 9 | (i - cur - 1) << 14;
    best = 3;
  }
  h = (q_rd32(s) * 2654435761u) >> w->sh4;
  cur = w->head4[h];
  w->head4[h] = i;
  pl = &w->node[2 * (i & (Q_WIN - 1))];
  pr = pl + 1;
  for (;;) {
    uint32_t *c, l;
    if (cur == Q_NIL || i - cur >= Q_WIN || !depth--) {
      *pl = *pr = Q_NIL;
      return m;
    }
    c = &w->node[2 * (cur & (Q_WIN - 1))];
    l = q_common(s, in + cur, ll < lr ? ll : lr, max);
    if (l > best) {
      uint32_t d = i - cur;
      best = l;
      *m++ = l | q_ds(d) << 9 | (d - 1) << 14;
      if (l == max) {
        *pl = c[0];
        *pr = c[1];
        return m;
      }
    }
    if (in[cur + l] < s[l]) {
      *pl = cur;
      pl = c + 1;
      cur = *pl;
      ll = l;
    } else {
      *pr = cur;
      pr = c;
      cur = *pr;
      lr = l;
    }
  }
}

static int q_cmp32(const void *a, const void *b) {
  uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b;
  return x < y ? -1 : x > y;
}

static void q_lengths(const uint32_t *f, int n, int lim, uint8_t *out) {
  uint32_t a[288], key[288];
  uint32_t cnt[33];
  int k = 0, i, root, leaf, next, avail, used, depth;
  uint32_t total;
  memset(out, 0, (size_t)n);
  for (i = 0; i < n; i++) if (f[i]) key[k++] = (f[i] > 0x3FFFFFu ? 0x3FFFFFu : f[i]) << 9 | (uint32_t)i;
  if (k < 2) {
    i = k ? (int)(key[0] & 511) : 0;
    out[i] = out[i ? 0 : 1] = 1;
    return;
  }
  qsort(key, (size_t)k, sizeof *key, q_cmp32);
  for (i = 0; i < k; i++) a[i] = key[i] >> 9;
  a[0] += a[1];
  root = 0;
  leaf = 2;
  for (next = 1; next < k - 1; next++) {
    if (leaf >= k || a[root] < a[leaf]) {
      a[next] = a[root];
      a[root++] = (uint32_t)next;
    } else a[next] = a[leaf++];
    if (leaf >= k || (root < next && a[root] < a[leaf])) {
      a[next] += a[root];
      a[root++] = (uint32_t)next;
    } else a[next] += a[leaf++];
  }
  a[k - 2] = 0;
  for (next = k - 3; next >= 0; next--) a[next] = a[a[next]] + 1;
  avail = 1;
  used = depth = 0;
  root = k - 2;
  next = k - 1;
  while (avail > 0) {
    while (root >= 0 && (int)a[root] == depth) {
      used++;
      root--;
    }
    while (avail > used) {
      a[next--] = (uint32_t)depth;
      avail--;
    }
    avail = 2 * used;
    depth++;
    used = 0;
  }
  memset(cnt, 0, sizeof cnt);
  for (i = 0; i < k; i++) cnt[(int)a[i] > lim ? lim : (int)a[i]]++;
  if ((int)a[0] > lim) {
    total = 0;
    for (i = 1; i <= lim; i++) total += cnt[i] << (lim - i);
    while (total > 1u << lim) {
      cnt[lim]--;
      for (i = lim - 1; !cnt[i]; i--) {}
      cnt[i]--;
      cnt[i + 1] += 2;
      total--;
    }
  }
  for (i = lim, next = 0; i > 0; i--) {
    uint32_t c = cnt[i];
    while (c--) out[key[next++] & 511] = (uint8_t)i;
  }
}

static void q_codes(const uint8_t *len, int n, uint16_t *code) {
  uint32_t cnt[16] = {0}, nx[16], c = 0;
  int i, b;
  for (i = 0; i < n; i++) cnt[len[i]]++;
  cnt[0] = 0;
  for (i = 1; i < 16; i++) nx[i] = c = (c + cnt[i - 1]) << 1;
  for (i = 0; i < n; i++) {
    uint32_t v, r = 0;
    if (!len[i]) continue;
    v = nx[len[i]]++;
    for (b = 0; b < len[i]; b++) r |= ((v >> b) & 1u) << (len[i] - 1 - b);
    code[i] = (uint16_t)r;
  }
}

static uint32_t q_tree(const uint8_t *all, int n, int use, uint8_t *cl, uint8_t *clx, int *ncl, uint8_t *cll,
                       int *hclen) {
  static const uint8_t order[19] = {16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15};
  uint32_t f[19] = {0}, bits;
  int i = 0, k = 0, j, r;
  while (i < n) {
    uint8_t v = all[i];
    for (r = 1; i + r < n && all[i + r] == v; r++) {}
    i += r;
    if (!v) {
      while ((use & 4) && r >= 11) {
        j = r > 138 ? 138 : r;
        cl[k] = 18;
        clx[k++] = (uint8_t)(j - 11);
        r -= j;
      }
      while ((use & 2) && r >= 3) {
        j = r > 10 ? 10 : r;
        cl[k] = 17;
        clx[k++] = (uint8_t)(j - 3);
        r -= j;
      }
    } else if ((use & 1) && r >= 4) {
      cl[k] = v;
      clx[k++] = 0;
      r--;
      while (r >= 3) {
        j = r > 6 ? (r < 9 ? r - 3 : 6) : r;
        cl[k] = 16;
        clx[k++] = (uint8_t)(j - 3);
        r -= j;
      }
    }
    while (r--) {
      cl[k] = v;
      clx[k++] = 0;
    }
  }
  for (j = 0; j < k; j++) f[cl[j]]++;
  q_lengths(f, 19, 7, cll);
  for (j = 19; j > 4 && !cll[order[j - 1]]; j--) {}
  *hclen = j;
  *ncl = k;
  bits = 14 + 3 * (uint32_t)j + 2 * f[16] + 3 * f[17] + 7 * f[18];
  for (j = 0; j < 19; j++) bits += f[j] * cll[j];
  return bits;
}

static uint64_t q_body(const QHist *h, const uint8_t *ll, const uint8_t *d) {
  uint64_t b = 0;
  int i;
  for (i = 0; i < 257; i++) b += (uint64_t)h->ll[i] * ll[i];
  for (i = 0; i < 29; i++) b += (uint64_t)h->ll[257 + i] * (uint32_t)(ll[257 + i] + q_lenx[i]);
  for (i = 0; i < 30; i++) b += (uint64_t)h->d[i] * (uint32_t)(d[i] + q_dx[i]);
  return b;
}

static void q_flatten(uint32_t *f, int n) {
  int i, s, k;
  uint32_t sum;
  while (n && !f[n - 1]) n--;
  for (s = 0, i = 1; i <= n; i++) {
    sum = f[s];
    k = i - s;
    if (i < n && f[i] && f[s]) {
      uint32_t t = 0, avg;
      int j;
      for (j = s; j < i; j++) t += f[j];
      avg = (t + (uint32_t)k / 2) / (uint32_t)k;
      if ((f[i] > avg ? f[i] - avg : avg - f[i]) * 4 <= avg + 4 && (avg > 3 || f[i] == f[s])) continue;
    } else if (i < n && !f[i] && !f[s]) continue;
    if (k >= 4 && sum) {
      uint32_t t = 0, avg;
      int j;
      for (j = s; j < i; j++) t += f[j];
      avg = (t + (uint32_t)k / 2) / (uint32_t)k;
      for (j = s; j < i; j++) f[j] = avg ? avg : 1;
    }
    s = i;
  }
}

static void q_try(QCode *c, const QHist *h, const uint32_t *fll, const uint32_t *fd, int full) {
  uint8_t ll[288], d[32], all[320], cl[336], clx[336], cll[19];
  int hl, hd, u, ncl, hclen;
  uint64_t body, b;
  q_lengths(fll, 286, 15, ll);
  q_lengths(fd, 30, 15, d);
  for (hl = 286; hl > 257 && !ll[hl - 1]; hl--) {}
  for (hd = 30; hd > 1 && !d[hd - 1]; hd--) {}
  memcpy(all, ll, (size_t)hl);
  memcpy(all + hl, d, (size_t)hd);
  body = q_body(h, ll, d);
  for (u = 7; u >= (full ? 0 : 7); u--) {
    b = body + q_tree(all, hl + hd, u, cl, clx, &ncl, cll, &hclen);
    if (b < c->bits) {
      c->bits = b;
      c->type = 2;
      memcpy(c->ll, ll, 286);
      memcpy(c->d, d, 30);
      memcpy(c->cl, cl, (size_t)ncl);
      memcpy(c->clx, clx, (size_t)ncl);
      memcpy(c->cll, cll, 19);
      c->ncl = ncl;
      c->hlit = hl;
      c->hdist = hd;
      c->hclen = hclen;
    }
  }
}

static uint64_t q_code(QCode *c, const QHist *h, int full) {
  int i;
  for (i = 0; i < 288; i++) c->ll[i] = i < 144 ? 8 : i < 256 ? 9 : i < 280 ? 7 : 8;
  for (i = 0; i < 32; i++) c->d[i] = 5;
  c->type = 1;
  c->bits = q_body(h, c->ll, c->d);
  q_try(c, h, h->ll, h->d, full);
  if (full) {
    QHist t = *h;
    q_flatten(t.ll, 286);
    q_flatten(t.d, 30);
    q_try(c, h, t.ll, t.d, 1);
  }
  return c->bits + 3;
}

static uint32_t q_sum(const uint32_t *f, int n) {
  uint32_t t = 0;
  int i;
  for (i = 0; i < n; i++) t += f[i];
  return t;
}

static int64_t q_estimate(const QHist *h) {
  uint32_t nl = q_sum(h->ll, 286), nd = q_sum(h->d, 30);
  int64_t b = 0;
  int i, u = 0;
  for (i = 0; i < 286; i++) if (h->ll[i]) {
    b -= (int64_t)h->ll[i] * q_lg(h->ll[i]);
    u++;
  }
  for (i = 0; i < 30; i++) if (h->d[i]) {
    b -= (int64_t)h->d[i] * q_lg(h->d[i]);
    u++;
  }
  if (nl) b += (int64_t)nl * q_lg(nl);
  if (nd) b += (int64_t)nd * q_lg(nd);
  return b + (int64_t)(60 * Q_ONE) + (int64_t)u * (7 * Q_ONE / 2);
}

static void q_costs(QCost *c, const QHist *h) {
  uint32_t nl = q_sum(h->ll, 286), nd = q_sum(h->d, 30);
  int32_t ln = q_lg(nl ? nl : 1), dn = q_lg(nd ? nd : 1), v;
  int i;
  for (i = 0; i < 256; i++) c->lit[i] = h->ll[i] ? ln - q_lg(h->ll[i]) : ln + Q_ONE;
  for (i = 3; i < 259; i++) {
    uint32_t s = q_lensym[i];
    v = h->ll[257 + s] ? ln - q_lg(h->ll[257 + s]) : ln + Q_ONE;
    c->len[i] = v + q_lenx[s] * Q_ONE;
  }
  for (i = 0; i < 30; i++) {
    v = h->d[i] ? dn - q_lg(h->d[i]) : dn + Q_ONE;
    c->dist[i] = v + q_dx[i] * Q_ONE;
  }
}

static inline void q_count(QHist *h, uint32_t t) {
  if (t & Q_LIT) h->ll[t & 255]++;
  else {
    h->ll[257 + q_lensym[Q_LEN(t)]]++;
    h->d[Q_DSYM(t)]++;
  }
}

static uint32_t q_path(QWork *w, const uint8_t *in, uint32_t n, int nblk) {
  int32_t *cost = w->cost;
  uint32_t i, k = 0;
  int b = nblk - 1;
  cost[n] = 0;
  for (i = n; i-- > 0;) {
    const QCost *c;
    const uint32_t *m0 = w->match + w->mstart[i], *m = w->match + w->mstart[i + 1];
    int32_t best, dc = 0x3FFFFFFF;
    uint32_t step = Q_LIT | in[i], from = 0;
    while (b && i < w->blk[b].pos0) b--;
    c = &w->costs[b];
    best = c->lit[in[i]] + cost[i + 1];
    while (m > m0) {
      uint32_t e = *--m, hi = Q_LEN(e), lo = m > m0 ? Q_LEN(m[-1]) + 1 : 3, l;
      int32_t v = c->dist[Q_DSYM(e)], got = 0x7FFFFFFF;
      const int32_t *cl = c->len, *cc = cost + i;
      if (v < dc) {
        dc = v;
        from = e;
      }
      if (hi - lo < 8) {
        int32_t lim = best - dc;
        uint32_t at = 0;
        for (l = hi; l >= lo; l--) {
          int32_t x = cl[l] + cc[l];
          at = x < lim ? l : at;
          lim = x < lim ? x : lim;
        }
        best = lim + dc;
        step = at ? (from & ~511u) | at : step;
        continue;
      }
      for (l = lo; l <= hi; l++) {
        int32_t x = cl[l] + cc[l];
        got = x < got ? x : got;
      }
      if (got + dc < best) {
        best = got + dc;
        for (l = hi; cl[l] + cc[l] != got; l--) {}
        step = (from & ~511u) | l;
      }
    }
    cost[i] = best;
    w->step[i] = step;
  }
  for (i = 0; i < n;) {
    uint32_t t = w->step[i];
    w->tok[k++] = t;
    i += t & Q_LIT ? 1 : Q_LEN(t);
  }
  return k;
}

static int q_cut(QWork *w, uint32_t ntok) {
  int64_t est[Q_MAXCHUNKS], gain[Q_MAXCHUNKS];
  int k = 0, i, j;
  uint32_t t, pos = 0;
  QHist sum;
  for (t = 0; t < ntok; t++) {
    if (t % Q_CHUNK == 0 && (ntok - t >= Q_CHUNK / 2 || !k)) {
      w->blk[k].tok0 = t;
      w->blk[k].pos0 = pos;
      w->blk[k].n = 0;
      memset(&w->merged[k++], 0, sizeof(QHist));
    }
    w->blk[k - 1].n++;
    q_count(&w->merged[k - 1], w->tok[t]);
    pos += w->tok[t] & Q_LIT ? 1 : Q_LEN(w->tok[t]);
  }
#define Q_JOIN(a) do { int64_t e_; for (j = 0; j < 286; j++) sum.ll[j] = w->merged[a].ll[j] + w->merged[(a) + 1].ll[j]; \
    for (j = 0; j < 30; j++) sum.d[j] = w->merged[a].d[j] + w->merged[(a) + 1].d[j]; \
    e_ = q_estimate(&sum); gain[a] = est[a] + est[(a) + 1] - e_; } while (0)
  memset(&sum, 0, sizeof sum);
  for (i = 0; i < k; i++) est[i] = q_estimate(&w->merged[i]);
  for (i = 0; i + 1 < k; i++) Q_JOIN(i);
  while (k > 1) {
    int b = 0;
    for (i = 1; i + 1 < k; i++) if (gain[i] > gain[b]) b = i;
    if (gain[b] <= 0) break;
    est[b] = est[b] + est[b + 1] - gain[b];
    for (j = 0; j < 286; j++) w->merged[b].ll[j] += w->merged[b + 1].ll[j];
    for (j = 0; j < 30; j++) w->merged[b].d[j] += w->merged[b + 1].d[j];
    w->blk[b].n += w->blk[b + 1].n;
    for (i = b + 1; i + 1 < k; i++) {
      w->merged[i] = w->merged[i + 1];
      w->blk[i] = w->blk[i + 1];
      est[i] = est[i + 1];
      gain[i] = gain[i + 1];
    }
    k--;
    if (b) Q_JOIN(b - 1);
    if (b + 1 < k) Q_JOIN(b);
  }
#undef Q_JOIN
  return k;
}

typedef struct { uint8_t *p, *end; uint64_t v; int n; int full; } QOut;

static inline void q_put(QOut *o, uint32_t v, int n) {
  o->v |= (uint64_t)v << o->n;
  o->n += n;
  while (o->n >= 8) {
    if (o->p < o->end) *o->p++ = (uint8_t)o->v;
    else o->full = 1;
    o->v >>= 8;
    o->n -= 8;
  }
}

static void q_write(QOut *o, QCode *c, const uint32_t *tok, uint32_t n, int last) {
  static const uint8_t order[19] = {16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15};
  int i;
  uint32_t t;
  q_put(o, (uint32_t)last, 1);
  q_put(o, (uint32_t)c->type, 2);
  if (c->type == 2) {
    q_codes(c->cll, 19, c->clc);
    q_put(o, (uint32_t)c->hlit - 257, 5);
    q_put(o, (uint32_t)c->hdist - 1, 5);
    q_put(o, (uint32_t)c->hclen - 4, 4);
    for (i = 0; i < c->hclen; i++) q_put(o, c->cll[order[i]], 3);
    for (i = 0; i < c->ncl; i++) {
      q_put(o, c->clc[c->cl[i]], c->cll[c->cl[i]]);
      if (c->cl[i] > 15) q_put(o, c->clx[i], c->cl[i] == 16 ? 2 : c->cl[i] == 17 ? 3 : 7);
    }
    q_codes(c->ll, 286, c->llc);
    q_codes(c->d, 30, c->dc);
  } else {
    q_codes(c->ll, 288, c->llc);
    q_codes(c->d, 32, c->dc);
  }
  for (t = 0; t < n && !o->full; t++) {
    uint32_t x = tok[t];
    if (x & Q_LIT) q_put(o, c->llc[x & 255], c->ll[x & 255]);
    else {
      uint32_t l = Q_LEN(x), s = q_lensym[l], ds = Q_DSYM(x);
      q_put(o, c->llc[257 + s], c->ll[257 + s]);
      q_put(o, l - q_lenb[s], q_lenx[s]);
      q_put(o, c->dc[ds], c->d[ds]);
      q_put(o, Q_DIST(x) - q_dbase[ds], q_dx[ds]);
    }
  }
  q_put(o, c->llc[256], c->ll[256]);
}

static void q_first(QWork *w, const uint8_t *in, uint32_t n) {
  uint32_t f[256] = {0}, i;
  QCost *c = &w->costs[0];
  int32_t ln = q_lg(n);
  for (i = 0; i < n; i++) f[in[i]]++;
  for (i = 0; i < 256; i++) {
    int32_t v = f[i] ? ln - q_lg(f[i]) : 12 * Q_ONE;
    c->lit[i] = v < 2 * Q_ONE ? 2 * Q_ONE : v;
  }
  for (i = 3; i < 259; i++) c->len[i] = (5 + q_lenx[q_lensym[i]]) * Q_ONE + (int32_t)q_lensym[i] * (Q_ONE / 8);
  for (i = 0; i < 30; i++) c->dist[i] = (4 + q_dx[i]) * Q_ONE;
  w->blk[0].pos0 = w->blk[0].tok0 = 0;
}

static uint32_t q_adler(const uint8_t *p, uint32_t n) {
  uint32_t a = 1, b = 0;
  while (n) {
    uint32_t k = n < 5552 ? n : 5552;
    n -= k;
    while (k--) {
      a += *p++;
      b += a;
    }
    a %= 65521;
    b %= 65521;
  }
  return b << 16 | a;
}

static long q_zlib(QWork *w, const uint8_t *in, uint32_t n, uint8_t *out, size_t cap) {
  QOut o;
  QCode code;
  uint32_t seg, i, ad;
  if (n < 8 || cap < 12) return 0;
  q_init();
  o.p = out;
  o.end = out + cap - 4;
  o.v = 0;
  o.n = o.full = 0;
  q_put(&o, 0x78, 8);
  q_put(&o, 0xDA, 8);
  for (i = 8; i < 16 && (1u << i) < n; i++) {}
  w->sh4 = 32 - (int)i;
  w->sh3 = i > 15 ? 17 : w->sh4;
  memset(w->head4, 0xFF, sizeof *w->head4 << (32 - w->sh4));
  memset(w->head3, 0xFF, sizeof *w->head3 << (32 - w->sh3));
  for (seg = 0; seg < n && !o.full; seg += Q_SEG) {
    uint32_t L = n - seg < Q_SEG ? n - seg : Q_SEG, k = 0, ntok;
    uint64_t best = (uint64_t)-1, gain;
    int nb = 1, bnb = 0, p, b;
    for (i = 0; i < L; i++) {
      uint32_t *m;
      if (w->matchcap < (size_t)k + 260) {
        size_t c = w->matchcap ? w->matchcap * 2 : 1u << 18;
        uint32_t *x = (uint32_t *)realloc(w->match, c * sizeof *x);
        if (!x) return -1;
        w->match = x;
        w->matchcap = c;
      }
      w->mstart[i] = k;
      m = w->match + k;
      k = (uint32_t)(q_find(w, in, seg + i, n, m) - w->match);
      if (L - i < 258 && seg + L < n) {
        uint32_t *e = w->match + k, left = L - i;
        while (e > m && (e == m + 1 ? 2 : Q_LEN(e[-2])) >= left) e--;
        if (e > m && Q_LEN(e[-1]) > left) e[-1] = (e[-1] & ~511u) | left;
        k = (uint32_t)(e - w->match);
      }
    }
    w->mstart[L] = k;
    q_first(w, in + seg, L);
    for (p = 0; p < Q_PASSES; p++) {
      uint64_t bits = 0;
      ntok = q_path(w, in + seg, L, nb);
      nb = q_cut(w, ntok);
      for (b = 0; b < nb; b++) {
        w->merged[b].ll[256] = 1;
        bits += q_code(&code, &w->merged[b], 0);
        q_costs(&w->costs[b], &w->merged[b]);
      }
      gain = best - bits;
      if (bits < best) {
        best = bits;
        bnb = nb;
        memcpy(w->best, w->tok, ntok * sizeof *w->tok);
        memcpy(w->bestblk, w->blk, (size_t)nb * sizeof *w->blk);
        memcpy(w->hist, w->merged, (size_t)nb * sizeof *w->hist);
      }
      if (p && (int64_t)gain < (int64_t)(bits >> Q_STOP)) break;
    }
    for (b = 0; b < bnb; b++) {
      q_code(&code, &w->hist[b], 1);
      q_write(&o, &code, w->best + w->bestblk[b].tok0, w->bestblk[b].n, b == bnb - 1 && seg + L == n);
    }
  }
  if (o.n) q_put(&o, 0, 8 - o.n);
  if (o.full) return 0;
  ad = q_adler(in, n);
  for (i = 0; i < 4; i++) *o.p++ = (uint8_t)(ad >> (24 - 8 * i));
  return (long)(o.p - out);
}

static long q_fatia(const uint8_t *in, size_t n, size_t setor, uint8_t *out, uint32_t *lens) {
  QWork *w = (QWork *)malloc(sizeof(QWork));
  size_t i, k = 0, pos = 0;
  if (!w) return -1;
  w->match = 0;
  w->matchcap = 0;
  for (i = 0; i < n; i += setor, k++) {
    size_t L = n - i < setor ? n - i : setor;
    long r = L > 13 && L < 0x40000000u ? q_zlib(w, in + i, (uint32_t)L, out + pos + 1, L - 2) : 0;
    if (r < 0) {
      free(w->match);
      free(w);
      return -1;
    }
    if (r) {
      out[pos] = 0x02;
      r++;
    } else {
      memcpy(out + pos, in + i, L);
      r = (long)L;
    }
    lens[k] = (uint32_t)r;
    pos += (size_t)r;
  }
  free(w->match);
  free(w);
  return (long)k;
}

S512_EXPORT("s512_modes")
int s512_modes(void) { return 4; }

#ifdef S512_QUICK_ONLY
S512_EXPORT("s512_quick_only")
int s512_quick_only(void) { return 1; }
#endif

S512_EXPORT("s512_fatia")
long s512_fatia(const uint8_t *in, size_t n, size_t setor, int margem, int modo, uint8_t *out, uint32_t *lens) {
#ifndef S512_QUICK_ONLY
  size_t zcap, i, k = 0, pos = 0;
  uint8_t *z;
#endif
  if (!setor || modo < 0 || modo > 3) return -1;
  if (modo == 3) return q_fatia(in, n, setor, out, lens);
#ifdef S512_QUICK_ONLY
  (void)margem;
  return -1;
#else
  zcap = compressBound((uLong)setor) + 16;
  z = (uint8_t *)malloc(zcap);
  if (!z) return -1;
  for (i = 0; i < n; i += setor, k++) {
    size_t L = n - i < setor ? n - i : setor;
    long r = codifica(in + i, L, margem, modo, out + pos, z, zcap);
    if (r < 0) {
      free(z);
      return -1;
    }
    lens[k] = (uint32_t)r;
    pos += (size_t)r;
  }
  free(z);
  return (long)k;
#endif
}

S512_EXPORT("s512_buffer")
uint8_t *s512_buffer(size_t n) {
  static uint8_t *p = 0;
  static size_t cap = 0;
  if (n > cap) {
    free(p);
    p = (uint8_t *)malloc(n);
    cap = p ? n : 0;
  }
  return p;
}
