"""backtest_leeno.py : 리노 규칙과 '파는 규칙'을 전 종목으로 다시 시험 (조회·계산 전용, 주문 기능 없음, 인터넷 연결 없음)

왜 필요한가
  2026-12-23 시험은 무작위 90종목으로 했습니다. 서버에는 이미 전 종목 2년치 일봉(bt/prices)이 있으므로
  같은 규칙을 전 종목에 돌려 결과가 그대로인지 확인합니다.

사용 (서버에서 한 줄)
  cd ~/market-lab && .venv/bin/python backtest_leeno.py
  → 화면에 표가 나오고 ~/market-lab-private/bt/leeno_summary.txt 에도 저장됩니다. 1~5분 [추정]

시험하는 것
  1) 진입 3가지 : 방배동 재료 다음날 조정 / 리노 준비된 주식 종가베팅 / 리노 3일차 시가
  2) 출구 3가지 : 다음날 시가 전량 / +5%·-5%·5일 / 5일 뒤 종가     (같은 진입에 출구만 바꿈)
  3) 갭 아침    : 급등 뒤 5일 안, 시가부터 종가까지 평균 등락률을 갭 크기별로
  4) 급락 다음날: 지수 -3%↓ 날 -5%↓ 종목을 다음날 시가에 사서 5일 뒤 종가에 매도
  5) 리노 스윙  : 큰 양봉 뒤 20일선이 다시 위로 돌면 다음날 시가 매수 → 전고점 익절 / -7% 또는 큰 양봉 저가 손절 / 40일
  [2026-12-24 추가: 리노 영상 44편에서 새로 나온 규칙]
  6) 종가베팅 후보 4가지 : 천장 돌파 / 강한 마감 / 지수 급락일의 최근 대장주 / 리노 매매 역산 모양 → 다음날 시가에 매도
  7) 기준봉 되돌림 : 1년 최대 거래량 + 10%↑ 양봉(기준봉) 뒤, 종가가 기준봉 종가보다 +10% 위로 갔다가
                    5~250일째에 위에서 내려와 기준봉 종가에 처음 닿으면 그 가격에 매수
                    → -10% 손절 / +30% 익절 / 60일. 최대 거래량이 아닌 양봉, 같은 종목의 다른 날, 아무 날과 비교
  8) 갭 크기별 하루 : 전날 거래대금 30억↑ 모든 종목의 시가 → 종가 (비용 빼기 전)
공통 조건 : 왕복 비용 0.45%(수수료·세금 0.25% + 슬리피지 0.2%), 같은 날 손절·익절이 겹치면 손절 먼저
기간 : 매수일 --to 기본값 2026-08-31 (2026-09-14부터 일봉에 애프터마켓 가격이 섞임)
"""
import argparse
import csv
import json
import random
from collections import defaultdict
from pathlib import Path

HOME = Path.home() / "market-lab-private"
COST = 0.0045
D, O, H, L, C, A, V = range(7)          # 하루치 자료의 자리: 날짜 시가 고가 저가 종가 거래대금(억) 거래량(대금÷평균가)


def read_prices(f):
    out = []
    with open(f, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            o, h, l, c, a = (float(r[k] or 0) for k in ("open", "high", "low", "close", "amount"))
            if min(o, h, l, c) > 0 and a > 0:             # 거래정지일 제외
                out.append((r["date"].replace("-", ""), o, h, l, c, a / 1e8, a / ((h + l + c) / 3)))
    return out


def chg(b, i):
    return round((b[i][C] / b[i - 1][C] - 1) * 100, 2)


def ma5(b, i):
    return sum(x[C] for x in b[i - 4:i + 1]) / 5


# ── 진입 : (이름, 산 날 번호, 산 가격, 방식) ─────────────────────────────
def enter_bangbae(b, ok):
    """재료일 = +10%&1,000억 / +15%&500억 / +20%&300억 → 다음날 -3%·-5% 지정가 (backtest_bangbae.py 와 같은 규칙)"""
    for i in range(6, len(b) - 2):
        p = chg(b, i)
        if not ok(b, i) or not any(p >= t and b[i][A] >= m for t, m in ((10, 1000), (15, 500), (20, 300))):
            continue
        c0, d1 = b[i][C], b[i + 1]
        if d1[O] <= c0 * 0.92:                             # -8% 갭하락 = 재료 훼손 의심 → 보류
            continue
        if d1[L] <= c0 * 0.97:
            plan = [(i + 1, (c0 * 0.97, c0 * 0.95))]
        elif d1[C] / c0 - 1 >= 0.05:                       # 다음날도 +5%↑ → 5일선까지 기다림
            plan = [(k, (ma5(b, k - 1), ma5(b, k - 1) * 0.98)) for k in range(i + 2, min(len(b), i + 7))]
        elif b[i + 2][O] <= d1[C] * 0.92:
            continue
        else:
            plan = [(i + 2, (d1[C] * 0.97, d1[C] * 0.95))]
        for k, levels in plan:
            fills = [min(q, b[k][O]) for q in levels if b[k][L] <= q]
            if fills:
                yield "방배동 재료 다음날 조정", k, sum(fills) / len(fills), "limit"
                break


def enter_ready(b, ok, amt, warm):
    """급등(+10%↑ 양봉) 뒤 3~10일, 3일 동안 저점이 1% 넘게 안 깨지고 음봉이 아니며 위꼬리가 짧은 날의 종가"""
    used = set()
    for t in range(warm + 3, len(b) - 1):
        x = b[t]
        rng = x[H] - x[L]
        if not ok(b, t) or x[C] < x[O] or not -3 <= chg(b, t) <= 10 or rng <= 0 or (x[H] - x[C]) / rng > 0.35:
            continue
        if not (x[L] >= b[t - 1][L] * 0.99 and b[t - 1][L] >= b[t - 2][L] * 0.99):
            continue
        for i in range(t - 3, max(t - 11, warm - 1), -1):
            y = b[i]
            if chg(b, i) >= 10 and y[A] >= amt and y[C] > y[O] and y[H] - y[C] < y[C] - y[O]:
                heavy_tail = any(z[A] >= 0.7 * y[A] and z[H] > z[L] and (z[H] - max(z[O], z[C])) / (z[H] - z[L]) >= 0.5
                                 for z in b[i + 1:t + 1])
                if i not in used and x[C] >= (y[O] + y[C]) / 2 and not heavy_tail:
                    used.add(i)
                    yield "리노 준비된 주식 종가베팅", t, x[C], "close"
                break


def enter_day3(b, ok, amt):
    """최근 250일 최대 거래량 + 10%↑ 양봉 → 3일차 시가"""
    for i in range(250, len(b) - 2):
        x = b[i]
        if ok(b, i) and chg(b, i) >= 10 and x[C] > x[O] and x[A] >= amt and x[V] >= max(y[V] for y in b[i - 249:i + 1]):
            yield "리노 3일차 시가", i + 2, b[i + 2][O], "open"


def swing(b, ok, amt):
    """최대 거래량 양봉 뒤 60일 안: 종가가 그 양봉 저가를 지키고, 5일 이상 내리던 20일선이 이틀 연속 오르면 다음날 시가 매수"""
    ma, total = [None] * len(b), 0.0
    for i, x in enumerate(b):                              # 20일선을 한 번에 계산
        total += x[C] - (b[i - 20][C] if i >= 20 else 0)
        ma[i] = total / 20 if i >= 19 else None
    last = -1
    for i in range(250, len(b) - 2):
        x = b[i]
        if i <= last or not ok(b, i) or chg(b, i) < 10 or x[C] <= x[O] or x[A] < amt or x[V] < max(y[V] for y in b[i - 249:i + 1]):
            continue
        for t in range(i + 2, min(i + 61, len(b) - 1)):
            if b[t][C] < x[L]:
                break
            if ma[t] > ma[t - 1] > ma[t - 2] and b[t][C] > ma[t] and all(ma[t - 2 - j] < ma[t - 3 - j] for j in range(5)):
                last, goal, px = t, max(y[H] for y in b[i:t + 1]), b[t + 1][O]
                if px < goal:
                    cut, res = max(x[L], px * 0.93), None
                    for k in range(t + 1, min(t + 42, len(b))):
                        y = b[k]
                        if (k > t + 1 and y[O] <= cut) or y[L] <= cut:
                            res = min(cut, y[O]) if k > t + 1 else cut
                        elif (k > t + 1 and y[O] >= goal) or y[H] >= goal:
                            res = max(goal, y[O]) if k > t + 1 else goal
                        if res:
                            break
                    yield b[t + 1][D], ((res or b[min(t + 41, len(b) - 1)][C]) / px - 1 - COST) * 100
                break


def record(b, i, amt):
    """1년(250일) 최대 거래량 + 10%↑ 양봉"""
    x = b[i]
    return i >= 250 and chg(b, i) >= 10 and x[C] > x[O] and x[A] >= amt and x[V] >= max(y[V] for y in b[i - 249:i + 1])


def enter_close(b, ok, amt, idx, rec):
    """새 종가베팅 후보. rec = 1년 최대 거래량 양봉이 나온 날 번호 모음"""
    ma, total = [None] * len(b), 0.0
    for i, x in enumerate(b):
        total += x[C] - (b[i - 20][C] if i >= 20 else 0)
        ma[i] = total / 20 if i >= 19 else None
    big = [0] * len(b)                                     # 최근 +10%↑·100억↑ 양봉이 며칠 전인지
    last = -999
    for i in range(1, len(b)):
        if b[i][A] >= 100 and b[i][C] > b[i][O] and chg(b, i) >= 10:
            last = i
        big[i] = i - last
    for i in range(61, len(b) - 1):
        x = b[i]
        if not ok(b, i):
            continue
        g, rng = chg(b, i), x[H] - x[L]
        if x[A] >= amt and 5 <= g <= 25 and x[C] > x[O] and rng > 0:
            if x[H] - x[C] <= 0.2 * rng:
                if x[C] > max(y[H] for y in b[i - 60:i]):
                    yield "천장 돌파(60일 최고가 위 마감)", i, x[C], "close"
                if x[A] >= 3 * sum(y[A] for y in b[i - 20:i]) / 20:
                    yield "강한 마감(대금 3배·상단 마감)", i, x[C], "close"
        if idx.get(x[D], 0) <= -1.5 and x[A] >= 50 and any(k in rec for k in (i - 3, i - 2, i - 1)):
            yield "지수 -1.5%↓ 날의 최근 대장주", i, x[C], "close"
        if big[i] <= 39 and x[A] >= 50 and -2 <= g <= 6 and ma[i] and 1.03 <= x[C] / ma[i] <= 1.20 and x[C] >= ma5(b, i):
            w = [y[V] for y in b[i - 40:i + 1]]
            top = max(w)
            if 0.10 <= x[V] / top <= 0.40 and 3 <= 40 - w.index(top) <= 30 and 0.5 <= x[V] / (sum(w[20:40]) / 20) <= 1.8 \
                    and 0.75 <= x[C] / max(y[H] for y in b[i - 60:i]) <= 0.95:
                yield "리노 매매 역산 모양", i, x[C], "close"


def pullback(b, days):
    """기준 날 종가 = 기준가. +10% 위로 간 뒤, 전날 종가가 기준가 위였다가 저가가 기준가에 닿은 첫 날 → (산 날 번호, 산 가격)"""
    for i in days:
        base, armed = b[i][C], False
        for t in range(i + 1, min(i + 251, len(b))):
            if armed and t - i >= 5 and b[t - 1][C] > base and b[t][L] <= base:
                yield t, min(base, b[t][O])
                break
            if b[t][C] >= base * 1.10:
                armed = True


def swing_exit(b, i, px, cut, win, hold):
    """-cut 손절 / +win 익절 / hold일 뒤 종가. 산 날 장중에 손절선까지 내려간 경우도 손절로 봄"""
    if b[i][O] > px and b[i][L] <= px * (1 - cut):
        return -cut
    for t in range(i + 1, i + hold + 1):
        x = b[t]
        if x[O] <= px * (1 - cut) or x[O] >= px * (1 + win):
            return x[O] / px - 1
        if x[L] <= px * (1 - cut):
            return -cut
        if x[H] >= px * (1 + win):
            return win
    return b[i + hold][C] / px - 1


# ── 출구 : 산 가격 대비 수익률(비용 빼기 전) ────────────────────────────
def out_next_open(b, k, px, how):
    return b[min(k + 1, len(b) - 1)][O] / px - 1


def out_hold5(b, k, px, how):
    return b[min(k + 5, len(b) - 1)][C] / px - 1


def out_5_5_5(b, k, px, how):
    win, cut = px * 1.05, px * 0.95
    for t in range(k if how == "open" else k + 1, min(k + 6, len(b))):
        x = b[t]
        if t > k and x[O] <= cut:
            return x[O] / px - 1
        if x[L] <= cut:
            return cut / px - 1
        if t > k and x[O] >= win:
            return x[O] / px - 1
        if x[H] >= win:
            return win / px - 1
    return b[min(k + 5, len(b) - 1)][C] / px - 1


EXITS = (("다음날 시가", out_next_open), ("+5/-5/5일", out_5_5_5), ("5일 뒤 종가", out_hold5))


# ── 통계 : 평균과 95% 구간 (같은 달 거래를 한 묶음으로 다시 뽑기) ────────
def stat(rows, reps=2000):
    """rows = [(수익률 %, 날짜)]"""
    if not rows:
        return None
    g = defaultdict(list)
    for r, d in rows:
        g[d[:6]].append(r)
    m = [(sum(v), len(v)) for v in g.values()]
    rnd, bs = random.Random(7), []
    for _ in range(reps):
        s = [m[rnd.randrange(len(m))] for _ in m]
        bs.append(sum(x[0] for x in s) / sum(x[1] for x in s))
    bs.sort()
    v = [r for r, _ in rows]
    return len(v), sum(v) / len(v), bs[int(reps * .025)], bs[int(reps * .975)], sum(x > 0 for x in v) / len(v) * 100


def stat_month(g, reps=2000):
    """g = {달: [합계, 건수, 음봉 수]} — 자료가 많은 표를 메모리 적게 쓰고 계산"""
    m = list(g.values())
    n = sum(x[1] for x in m)
    if not n:
        return None
    rnd, bs = random.Random(7), []
    for _ in range(reps):
        s = [m[rnd.randrange(len(m))] for _ in m]
        bs.append(sum(x[0] for x in s) / max(1, sum(x[1] for x in s)))
    bs.sort()
    return n, sum(x[0] for x in m) / n, bs[int(reps * .025)], bs[int(reps * .975)], sum(x[2] for x in m) / n * 100


def line(name, rows):
    s = stat(rows)
    return f"  {name:<26} 자료 없음" if not s else f"  {name:<26} {s[0]:>6}건  평균 {s[1]:+.2f}%  95% {s[2]:+.2f}~{s[3]:+.2f}  플러스 {s[4]:.1f}%"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prices", default=str(HOME / "bt/prices"))
    ap.add_argument("--listing", default=str(HOME / "bt/listing.csv"))
    ap.add_argument("--shares", default="", help="종목별 주식 수 JSON(비우면 자동으로 찾음)")
    ap.add_argument("--cap", type=float, default=1500, help="시가총액 하한(억원)")
    ap.add_argument("--amt", type=float, default=300, help="급등일 거래대금 하한(억원)")
    ap.add_argument("--from", dest="frm", default="20241104")
    ap.add_argument("--to", default="20260831")
    ap.add_argument("--out", default=str(HOME / "bt/leeno_summary.txt"))
    a = ap.parse_args()
    pr = Path(a.prices)
    if not (pr / "_KOSPI.csv").exists() or not Path(a.listing).exists():
        print(f"일봉 자료를 찾지 못했습니다: {pr}\n이 파일은 전 종목 일봉이 있는 서버(Lightsail)에서 실행해야 합니다.")
        return
    with open(a.listing, encoding="utf-8") as f:
        market = {r["code"]: ("KOSDAQ" if "KOSDAQ" in r["market"].upper() or "코스닥" in r["market"] else "KOSPI") for r in csv.DictReader(f)}
    if a.shares:
        shares = {k: float(v) for k, v in json.loads(Path(a.shares).read_text(encoding="utf-8")).items()}
    else:
        import riskinfo
        shares = riskinfo.Risk("2026-12-23", use_dart=False).shares
    index, level = {}, {}
    for m in ("KOSPI", "KOSDAQ"):
        with open(pr / f"_{m}.csv", encoding="utf-8") as f:
            r = [(x["date"].replace("-", ""), float(x["close"])) for x in csv.DictReader(f)]
        index[m] = {r[i][0]: (r[i][1] / r[i - 1][1] - 1) * 100 for i in range(1, len(r))}
        level[m] = dict(r)
    first = min(index["KOSPI"])
    trades, gaps, crash, sw, n, no_cap = defaultdict(list), [], defaultdict(list), [], 0, 0
    pull, daygap = defaultdict(list), defaultdict(lambda: defaultdict(lambda: [0.0, 0, 0]))
    bins = ((-99, -2), (-2, 0.5), (0.5, 2), (2, 3), (3, 5), (5, 8), (8, 15), (15, 31))
    for f in sorted(pr.glob("[0-9]*.csv")):
        code, b = f.stem, read_prices(f)
        sh = shares.get(code)
        if not sh or len(b) < 30:
            no_cap += not sh
            continue
        n += 1
        warm = 250 if b[0][0] > str(int(first) + 100) else 9          # 기간 중 새로 상장한 종목은 첫 250일 제외
        ok = lambda b, i: b[i][C] >= 1000 and b[i][C] * sh / 1e8 >= a.cap
        for gen in (enter_bangbae(b, ok), enter_ready(b, ok, a.amt, warm), enter_day3(b, ok, a.amt)):
            for name, k, px, how in gen:
                if a.frm <= b[k][D] <= a.to:
                    trades[name].append((b[k][D], [(fn(b, k, px, how) - COST) * 100 for _, fn in EXITS]))
        sw += [(r, d) for d, r in swing(b, ok, a.amt) if a.frm <= d <= a.to]
        mk = market.get(code, "KOSPI")
        rec = [i for i in range(250, len(b)) if ok(b, i) and record(b, i, min(a.amt, 300))]
        for name, k, px, how in enter_close(b, ok, a.amt, index[mk], set(rec)):
            if a.frm <= b[k][D] <= a.to and k >= warm:
                trades[name].append((b[k][D], [(fn(b, k, px, how) - COST) * 100 for _, fn in EXITS]))
        rs, plain = set(rec), [i for i in range(250, len(b)) if ok(b, i) and b[i][A] >= min(a.amt, 300) and chg(b, i) >= 10 and b[i][C] > b[i][O]]
        pool = [i for i in range(250, len(b)) if ok(b, i) and b[i][A] >= 10]
        rnd = random.Random(int(code) if code.isdigit() else 1)
        near = []                                                      # 같은 종목, 기준봉 앞뒤 60일 안의 다른 날(기준봉마다 6일)
        for i in rec:
            js = [j for j in range(max(250, i - 60), min(len(b) - 20, i + 60)) if abs(j - i) > 5 and j not in rs]
            near += rnd.sample(js, min(6, len(js)))
        for name, days in (("기준봉(1년 최대 거래량 + 10%↑ 양봉)", rec), ("비교: 10%↑ 양봉, 최대 거래량 아님", [i for i in plain if i not in rs]),
                           ("비교: 같은 종목, 기준봉 앞뒤 60일의 다른 날", near), ("비교: 아무 날 종가", rnd.sample(pool, min(30, len(pool))))):
            for t, px in dict.fromkeys(pullback(b, days)):
                if a.frm <= b[t][D] <= a.to and t + 60 < len(b) and b[t + 60][D] <= "20260911":
                    r = (swing_exit(b, t, px, .10, .30, 60) - COST) * 100
                    pull[name, "-10/+30/60일"].append((r, b[t][D]))
                    pull[name, "-7/+15/20일"].append(((swing_exit(b, t, px, .07, .15, 20) - COST) * 100, b[t][D]))
                    if b[t][C] >= px:                                  # 그날 종가가 기준가를 지켰을 때만, 종가에 매수
                        c1 = b[t][C]
                        pull[name, "지킨 날 종가 매수"].append(((swing_exit(b, t, c1, .10, .30, 60) if b[t][O] <= c1 else
                                                          swing_exit(b[:t] + [(b[t][D], c1, c1, c1, c1, 0, 0)] + b[t + 1:t + 62], t, c1, .10, .30, 60)) * 100 - COST * 100, b[t][D]))
        for i in range(max(warm, 1), len(b)):
            x, p = b[i], b[i - 1]
            if p[A] >= 30 and p[C] >= 1000 and p[C] * sh / 1e8 >= a.cap and a.frm <= x[D] <= a.to:
                gp = (x[O] / p[C] - 1) * 100
                for j, (lo, hi) in enumerate(bins):
                    if lo <= gp < hi:
                        q = daygap[j][x[D][:6]]
                        q[0] += (x[C] / x[O] - 1) * 100
                        q[1] += 1
                        q[2] += x[C] < x[O]
        seen, idx = set(), index[market.get(code, "KOSPI")]
        for i in range(20, len(b) - 7):
            if ok(b, i) and chg(b, i) >= 10 and b[i][C] > b[i][O] and b[i][A] >= max(a.amt, 300):
                for t in range(i + 1, i + 6):                          # 급등 뒤 5일 안의 아침
                    x = b[t]
                    if x[D] not in seen and a.frm <= x[D] <= a.to:
                        seen.add(x[D])
                        if x[H] > x[L]:
                            gaps.append(((x[O] / b[t - 1][C] - 1) * 100, (x[C] / x[O] - 1) * 100, x[D]))
            if i >= 25 and ok(b, i) and idx.get(b[i][D], 0) <= -3 and chg(b, i) <= -5 and b[i][A] >= 30 and a.frm <= b[i][D] <= a.to:
                crash[b[i + 1][D]].append((b[i + 5][C] / b[i + 1][O] - 1 - COST) * 100)
    T = [f"[리노·출구 전 종목 시험] {n}종목 · 매수일 {a.frm}~{a.to} · 시총 {a.cap:g}억↑ · 급등일 대금 {a.amt:g}억↑ · 비용 0.45%",
         f"  (주식 수를 몰라 뺀 종목 {no_cap}개, 상장폐지 종목은 자료에 없음)"]
    for name in ("방배동 재료 다음날 조정", "리노 준비된 주식 종가베팅", "리노 3일차 시가"):
        q = trades[name]
        T.append(f"\n■ {name}")
        T += [line(ex, [(r[j], d) for d, r in q]) for j, (ex, _) in enumerate(EXITS)]
        T.append(line("차이: 다음날 시가 - 5/5/5", [(r[0] - r[1], d) for d, r in q]))
    T.append("\n■ 리노 20일선 전환 스윙 (전고점 익절 / -7% 손절 / 최대 40일)")
    T.append(line("자기 규칙대로", sw))
    T.append("\n■ 급등 뒤 5일 안의 아침: 시가 → 종가 (마이너스면 시가에 파는 편이 나음)")
    for lo, hi, nm in ((-99, -2, "갭 -2% 아래"), (-2, 0, "갭 -2~0%"), (0, 2, "갭 0~+2%"), (2, 5, "갭 +2~5%"), (5, 10, "갭 +5~10%"), (10, 99, "갭 +10% 위"), (2, 99, "갭 +2% 이상 합계")):
        T.append(line(nm, [(r, d) for g, r, d in gaps if lo <= g < hi]))
    T.append("\n■ 지수 -3%↓ 다음날 시가에 -5%↓ 종목 매수, 5일 뒤 종가 (날짜마다 같은 무게)")
    day = [(sum(v) / len(v), d) for d, v in crash.items()]
    T.append(line("날짜별 평균", day))
    if day:
        T.append(f"  최악의 날 {min(day)[0]:+.1f}% ({min(day)[1]}) · 날짜 수 {len(day)}")
    T.append("\n■ [추가] 종가베팅 후보: 종가에 사서 다음날 시가에 매도 (괄호 = 다음날 시가 - 5/5/5 차이)")
    for name in ("천장 돌파(60일 최고가 위 마감)", "강한 마감(대금 3배·상단 마감)", "지수 -1.5%↓ 날의 최근 대장주", "리노 매매 역산 모양"):
        q = trades[name]
        s = stat([(r[0] - r[1], d) for d, r in q])
        T.append(line(name, [(r[0], d) for d, r in q]) + (f"  ({s[1]:+.2f}%p)" if s else ""))
    T.append("\n■ [추가] 기준봉 되돌림: 기준가(기준봉 종가)까지 처음 내려오면 매수")
    when = sorted(d for _, d in pull["기준봉(1년 최대 거래량 + 10%↑ 양봉)", "-10/+30/60일"])
    if when:
        T.append(f"  (첫 매수 {when[0]} ~ 마지막 매수 {when[-1]}, {len({d[:6] for d in when})}개월. 앞의 1년은 '1년 최대 거래량'을 찾는 데 쓰여 빠집니다)")
    for name in ("기준봉(1년 최대 거래량 + 10%↑ 양봉)", "비교: 10%↑ 양봉, 최대 거래량 아님", "비교: 같은 종목, 기준봉 앞뒤 60일의 다른 날", "비교: 아무 날 종가"):
        T.append(f" {name}")
        T += [line(x, pull[name, x]) for x in ("-10/+30/60일", "-7/+15/20일", "지킨 날 종가 매수")]
    T.append("  → 기준봉 줄의 95% 구간이 0보다 위이고 세 비교 줄보다 모두 뚜렷이 높을 때만 소액 관찰 후보로 올립니다. 아니면 버립니다.")
    T.append("\n■ [추가] 갭 크기별 그날 하루: 시가 → 종가 (전날 거래대금 30억↑ 모든 종목, 비용 빼기 전)")
    for j, (lo, hi) in enumerate(bins):
        s = stat_month(daygap[j])
        nm = f"갭 {lo:+g}~{hi:+g}%" if lo > -99 else "갭 -2% 아래"
        T.append(f"  {nm:<26} 자료 없음" if not s else f"  {nm:<26} {s[0]:>6}건  평균 {s[1]:+.2f}%  95% {s[2]:+.2f}~{s[3]:+.2f}  음봉 {s[4]:.1f}%")
    T.append("  → 갭이 커질수록 평균이 내려가면 '갭 뜬 아침에는 시가에 판다'가 전 종목에서도 맞는 것입니다.")
    T.append("\n판정: '차이' 줄의 95% 구간이 0보다 위면 기본 출구를 다음날 시가로 바꿀 근거가 됩니다. 0을 걸치면 바꾸지 않습니다.")
    text = "\n".join(T)
    print(text)
    Path(a.out).write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
