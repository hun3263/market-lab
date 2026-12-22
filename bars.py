"""bars.py : 큰 차트용 장기 월봉과 5분봉 모으기 (조회 전용 · 주문 기능 없음). 2026-12-22 사용자 결정

만드는 파일 (공개 사이트에 올라감 → 관심종목은 넣지 않음)
  data/market/long.json        지수 2(코스피·코스닥) + 해외 ETF 6 의 월봉 전체. 연봉은 화면에서 월봉을 묶어 만듦
                               행 = [그 달 첫 거래일, 시가, 고가, 저가, 종가, 거래대금(원, 해외는 0)]
  data/market/min/<키>.json     5분봉 최근 KEEP_DAYS 거래일. 키 = KOSPI·KOSDAQ·QQQ·SPY·종목코드(그날 거래대금 상위 15)
                               days = {날짜: [[HHMM, 시가, 고가, 저가, 종가, 거래량], ...]}, 시각 = 봉이 시작한 시각
  data/market/min/index.json   있는 파일 목록 {키: 마지막 날짜}

언제      noon  : 해외 5분봉(QQQ·SPY, 각 2쪽) + 달이 바뀐 뒤 첫 회차에 월봉
          close : 지수·상위 종목 5분봉(각 1쪽)
요청 수    close 약 17회, noon 4회(첫날만 30회), 월봉은 한 달에 한 번 약 15회 [추정]
시각      국내 09:00~15:30(KST), 해외 정규장 09:30~15:55(미국 동부). 해외 분봉은 24시간이 섞여 오므로 정규장만 남김
시험      python3 bars.py --dry   → 종류마다 1쪽씩만 받아 개수와 마지막 봉만 출력(파일을 만들지 않음, 요청 최대 7회)
"""
import datetime as dt
import re
import sys
from pathlib import Path

from market import GLOBAL, KST, _num, _us_session, _ymd, load_json, save_json

IDX = (("코스피", "KOSPI", "001"), ("코스닥", "KOSDAQ", "101"))
US_MIN = (("QQQ", "ND"), ("SPY", "NY"))
IV = "5"                 # 분봉 간격(분). 15·30·60분은 화면에서 묶음
KEEP_DAYS = 5            # 보관 거래일 수
DROP_DAYS = 10           # 마지막 자료가 이보다 오래된(달력일) 종목 파일은 정리
COLS = ["HHMM", "open", "high", "low", "close", "vol"]


def _n(v, nd=2):
    """파일 크기를 줄이려고 정수면 정수로"""
    v = round(v, nd)
    return int(v) if v == int(v) else v


def _err(notes, label, e):
    notes.append(f"{label} 실패 ({type(e).__name__})")
    print(f"[경고] {label}: {type(e).__name__}", file=sys.stderr)


def _div(last, known):
    """업종 지수 값이 100배 정수로 오는지(515814 = 5158.14) 이미 아는 종가와 비교해 판정. 아는 값이 없으면 100배로 봄(2026-12-22 확인)"""
    return 100.0 if not known or 50 < last / known < 200 else 1.0


def parse_min(rows, lo, hi, div=1.0):
    """분봉 응답 → {날짜: {HHMM: [HHMM, 시, 고, 저, 종, 거래량]}} (lo~hi 시각만)"""
    out = {}
    for r in rows:
        ts = str(r.get("cntr_tm") or "")
        if len(ts) < 12 or not lo <= ts[8:12] <= hi:
            continue
        try:
            o, h, l, c = (_num(r.get(k)) / div for k in ("open_pric", "high_pric", "low_pric", "cur_prc"))
            v = _num(r.get("trde_qty"))
        except ValueError:
            continue
        if min(o, h, l, c) > 0:
            out.setdefault(_ymd(ts), {})[ts[8:12]] = [ts[8:12], _n(o), _n(h), _n(l), _n(c), int(v)]
    return out


def save_min(folder, key, name, tz, got):
    """받은 날짜를 기존 파일에 합쳐 최근 KEEP_DAYS 일만 저장. 같은 날은 봉이 더 적으면(중간에 잘린 쪽) 덮어쓰지 않음"""
    f = folder / f"{key}.json"
    days = load_json(f, {}).get("days") or {}
    for d, m in got.items():
        if len(m) >= len(days.get(d, [])):
            days[d] = [m[t] for t in sorted(m)]
    if not days:
        return
    save_json(f, {"key": key, "name": name, "tz": tz, "iv": int(IV), "cols": COLS, "days": {d: days[d] for d in sorted(days)[-KEEP_DAYS:]}})


def min_index(src, code, known):
    rows = src._rows(src._call("/api/dostk/chart", "ka20005", {"inds_cd": code, "tic_scope": IV}), "inds_min_pole_qry")
    last = max(rows, key=lambda r: str(r.get("cntr_tm") or ""), default=None)
    return parse_min(rows, "0900", "1530", _div(_num(last.get("cur_prc")), known) if last else 1.0)


def min_stock(src, code, d):
    return parse_min(src._rows(src._call("/api/dostk/chart", "ka10080", {
        "stk_cd": code, "tic_scope": IV, "upd_stkpc_tp": "1", "base_dt": d.strftime("%Y%m%d")}), "stk_min_pole_chart_qry"), "0900", "1530")


def min_us(src, code, ex, pages=2):
    got = parse_min(src._rows(src._call("/api/us/chart", "usa06011", {
        "stex_tp": ex, "stk_cd": code, "tic_scope": IV, "upd_stkpc_tp": "1", "exrt_appl_tp": "0"}, pages=pages), "result_list"), "0930", "1555")
    today, closed = _us_session()
    return {k: v for k, v in got.items() if k < _ymd(today) or (k == _ymd(today) and closed)}   # 끝나지 않은 미국 장은 저장하지 않음


def month_index(src, code, d, known):
    rows = sorted((r for r in src._rows(src._call("/api/dostk/chart", "ka20008", {"inds_cd": code, "base_dt": d.strftime("%Y%m%d")}, pages=2),
                                        "inds_mth_pole_qry") if r.get("dt")), key=lambda r: r["dt"])
    div = _div(_num(rows[-1]["cur_prc"]), known) if rows else 1.0
    return [[_ymd(r["dt"])] + [_n(_num(r.get(k)) / div) for k in ("open_pric", "high_pric", "low_pric", "cur_prc")] + [int(_num(r.get("trde_prica")) * 1e6)] for r in rows]


def month_us(src, code, ex, pages=5):
    rows = sorted((r for r in src._rows(src._call("/api/us/chart", "usa06014", {"stex_tp": ex, "stk_cd": code, "upd_stkpc_tp": "1", "exrt_appl_tp": "0"},
                                                  pages=pages), "result_list") if r.get("dt")), key=lambda r: r["dt"])
    return [[_ymd(r["dt"])] + [_n(_num(r.get(k)), 4) for k in ("open_pric", "high_pric", "low_pric", "cur_prc")] + [0] for r in rows]


def update_long(src, d, base, known, notes):
    """월봉: 이번 달에 아직 안 받은 것만(다 받으면 다음 달까지 요청 없음). 실패한 것은 다음 날 noon 에 다시"""
    f, month = base / "long.json", d.strftime("%Y-%m")
    j = load_json(f, {})
    data, done = j.get("data") or {}, j.get("done") or {}
    jobs = [(n, lambda c=c, n=n: month_index(src, c, d, known.get(n))) for n, _, c in IDX] + [(c, lambda c=c, ex=ex: month_us(src, c, ex)) for c, ex, _ in GLOBAL]
    changed = False
    for key, fn in jobs:
        if done.get(key) == month:
            continue
        try:
            rows = fn()
        except Exception as e:
            _err(notes, f"월봉 {key}", e)
            continue
        if rows and len(rows) >= len(data.get(key) or []) // 2:      # 갑자기 확 줄어든 응답은 버리고 예전 것을 유지
            data[key], done[key], changed = rows, month, True
    if changed:
        save_json(f, {"updated": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "done": done, "data": data,
                      "cols": ["첫 거래일", "open", "high", "low", "close", "amount원"], "basis": "월봉. 지수 ka20008, 해외 ETF usa06014(수정주가). 출처 키움 REST"})


def update(src, d, session, out_dir, top, notes):
    """collect.build_snapshot 이 회차마다 부름. top = 그날 거래대금 상위 종목 [{code, name}, ...]"""
    if not hasattr(src, "_call") or session not in ("noon", "close"):
        return
    base = Path(out_dir) / "market"
    folder = base / "min"
    folder.mkdir(parents=True, exist_ok=True)
    ix = load_json(base / "series.json", {}).get("index") or {}
    known = {n: ix[n][-1][1] for n, _, _ in IDX if ix.get(n)}
    if session == "noon":
        update_long(src, d, base, known, notes)
        jobs = [(c, c, "ET", lambda c=c, ex=ex: min_us(src, c, ex, 2 if (folder / f"{c}.json").exists() else 15)) for c, ex in US_MIN]   # 처음 한 번만 15쪽(5거래일)
    else:
        jobs = [(k, n, "KST", lambda c=c, n=n: min_index(src, c, known.get(n))) for n, k, c in IDX]
        jobs += [(s["code"], s.get("name") or s["code"], "KST", lambda c=s["code"]: min_stock(src, c, d)) for s in top if re.fullmatch(r"[0-9A-Z]{6}", s["code"])]
    fails = 0
    for key, name, tz, fn in jobs:
        try:
            save_min(folder, key, name, tz, fn())
        except Exception as e:
            fails += 1
            print(f"[경고] 5분봉 {key}: {type(e).__name__}", file=sys.stderr)
    if fails:
        notes.append(f"5분봉 실패 {fails}/{len(jobs)}종목")
    keys, cut = {}, (d - dt.timedelta(days=DROP_DAYS)).isoformat()
    for f in sorted(folder.glob("*.json")):
        if f.name == "index.json":
            continue
        last = max(load_json(f, {}).get("days") or {"": 0})
        if re.fullmatch(r"[0-9A-Z]{6}", f.stem) and last < cut and f.stem not in ("KOSDAQ",):
            f.unlink()                      # 이 프로그램이 만든 min/ 폴더의 오래된 종목 파일만 정리
        else:
            keys[f.stem] = last
    save_json(folder / "index.json", {"updated": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "iv": int(IV), "keys": keys})


def dry():
    import collect
    src, d = collect.KiwoomSource("close"), dt.datetime.now(KST).date()
    for label, fn in (("코스피 월봉", lambda: month_index(src, "001", d, None)), ("QQQ 월봉", lambda: month_us(src, "QQQ", "ND", pages=1)),
                      ("코스피 5분봉", lambda: min_index(src, "001", None)), ("삼성전자 5분봉", lambda: min_stock(src, "005930", d)), ("QQQ 5분봉", lambda: min_us(src, "QQQ", "ND", pages=1))):
        try:
            r = fn()
        except Exception as e:
            print(f"[시험] {label}: 실패 {type(e).__name__}")
            continue
        if isinstance(r, list):
            print(f"[시험] {label}: {len(r)}개 · 처음 {r[0] if r else None} · 마지막 {r[-1] if r else None}")
        else:
            print(f"[시험] {label}: {len(r)}일 · " + ", ".join(f"{k} {len(v)}봉" for k, v in sorted(r.items())[-6:]) + (f" · 마지막 {r[max(r)][max(r[max(r)])]}" if r else ""))


if __name__ == "__main__":
    if "--dry" in sys.argv:
        dry()
    else:
        print("collect.py 가 회차마다 자동으로 부릅니다. 시험은 python3 bars.py --dry")
