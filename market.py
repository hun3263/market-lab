"""market.py : 날짜마다 쌓아 가는 '시장 시계열'과 '히트맵·상대강도(RS)' 자료를 만듭니다. collect.py 가 부릅니다.

만드는 파일
  data/market/series.json   지수 일봉(종가·거래대금), 투자자별 일별 순매수, 상승·하락 종목 수, 대차잔고, 지수 PER(추정)
                            → 화면이 이 파일 하나로 RSI·ADR·누적 수급·거래대금 통계 차트를 그립니다. 매 회차 덮어씀(누적 보존).
  data/heat/날짜.json        시가총액 상위 300 종목(히트맵·RS·PER·업종 PER). 회차마다 덮어씀.

키움 API (조회 전용)
  ka20006 업종일봉   지수 종가·거래대금 (단위는 ka20003 오늘 값과 비교해 자동 판정)
  ka10051 업종별투자자순매수(기준일자 지정) → 6개월 백필 1회, 이후 매일 1일 추가
  ka10068 대차거래추이(기간)   ka10099 종목 리스트(상장주식수·업종명)   ka20002 업종별주가(전 종목 등락률)
  ka10001 주식기본정보(PER·PBR·ROE)   ka10081 일봉(RS 계산용 1년 수익률)

계산 기준
  RS(IBD식): 점수 = 2×3개월 + 6개월 + 9개월 + 12개월 수익률(63·126·189·252거래일), 유니버스 안 백분위 1~99
  지수·업종 PER(추정): Σ시가총액 ÷ Σ(시가총액/PER), PER>0(흑자) 종목만. KRX 공식 지수 PER 과 다를 수 있음
"""
import datetime as dt
import json
import math
import os
import sys
import time
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
UNIVERSE_N = int(os.environ.get("UNIVERSE_N", "300"))
FLOW_BACKFILL_DAYS = 250            # 약 1년
FLOW_FILL_PER_RUN = 90              # 한 회차에 채우는 과거 일수 상한(코스피·코스닥 1번씩 = 180회 요청). 나머지는 다음 회차가 이어서 채움
# 투자자 세부(2026-12-28): 같은 ka10051 응답에 들어 있는 칸. series.json 의 flows[날짜][시장]["d"] 배열 순서이고 단위는 억원
FLOW_DETAIL = (("금융투자", "sc_netprps"), ("연기금", "endw_netprps"), ("투신", "invtrt_netprps"), ("사모", "samo_fund_netprps"),
               ("보험", "insrnc_netprps"), ("은행", "bank_netprps"), ("기타금융", "jnsinkm_netprps"), ("국가", "natn_netprps"),
               ("기타법인", "etc_corp_netprps"), ("내국인대우외국인", "native_trmt_frgnr_netprps"))
CACHE = Path(os.environ.get("MLAB_CACHE", Path.home() / ".market-lab-cache"))
MARKETS = (("코스피", "0", "001"), ("코스닥", "1", "101"))
# 해외 대용 ETF (키움 usa06012 미국주식 일봉). 거래소 코드: ND 나스닥, NY 뉴욕(Arca 포함), NA 아멕스
# 키움 REST에 미국 지수·선물 일봉이 없어 ETF 전일 종가로 대신함(2026-12-09 사용자 결정 D2)
GLOBAL = (("QQQ", "ND", "나스닥100"), ("SPY", "NY", "S&P500"), ("IBIT", "ND", "비트코인"),
          ("ETHA", "ND", "이더리움"), ("GLD", "NY", "금"), ("TLT", "ND", "미국채20년"))
GLOBAL_KEEP = 400                   # 종목별 보관 일수(약 1년 7개월)
SHORT_N = int(os.environ.get("SHORT_N", "50"))   # 공매도 추이 대상: 시가총액 상위 N (히트맵 유니버스 순서)
SHORT_SUM = 60                      # short.json(요약)에 남기는 최근 거래일 수. 종목별 전체 기록은 market/short/<코드>.json, 보관 기한 없음(2026-12-21 사용자 결정)
SHORT_COLS = ["date", "close", "shortQty", "shortPct", "shortAmt원", "shortAvg"]


def _num(s):
    return abs(float(str(s).replace(",", "").replace("+", "").strip() or 0))


def _snum(s):
    """키움 숫자 문자열 → 실수. '+1,234' '-1234' 외에 '--1234'(음수 표기 중복)·'' 같은 값도 처리"""
    t = str(s if s is not None else "").replace(",", "").replace("+", "").strip()
    if not t:
        return 0.0
    try:
        return float(t)
    except ValueError:
        neg = t.startswith("-")
        try:
            v = float(t.lstrip("-").strip() or 0)
        except ValueError:
            raise ValueError(f"숫자로 바꿀 수 없는 값: {s!r}")
        return -v if neg else v


def _ymd(s):
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"


def _us_session(now=None):
    """미국 동부 기준 (오늘 날짜 YYYYMMDD, 오늘 정규장이 끝났는지). 16:30 ET 이후를 '끝남'으로 본다.
    키움 미국 일봉은 장 시작 전에도 오늘 날짜 행(전일 종가 복사, 거래량 일부)을 주므로 이 기준으로 걸러낸다."""
    from zoneinfo import ZoneInfo
    t = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    return t.strftime("%Y%m%d"), (t.hour, t.minute) >= (16, 30)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def _unit(raw, known_won):
    """원본 숫자(raw)와 원 단위 기준값(known_won)을 비교해 1·천·백만·억 중 맞는 배수를 고릅니다."""
    if not raw or not known_won:
        return None
    r = known_won / raw
    return min((1, 1e3, 1e6, 1e8), key=lambda c: abs(math.log10(r) - math.log10(c)))


def is_common(code, name):
    """보통주만(우선주·스팩·ETF·ETN·리츠 제외). 우선주는 종목코드 끝자리가 0 이 아님."""
    from collect import is_etf
    n = name or ""
    return (code[-1] == "0" and not is_etf(n) and "스팩" not in n and "기업인수목적" not in n
            and not n.endswith("리츠") and "ETN" not in n)


# ───────────────────────── 키움에서 받기 ─────────────────────────
class KiwoomMarket:
    def __init__(self, src):
        self.s = src
        self.hl = {}                # 지수 일봉의 시가·고가·저가 (index_daily 가 채움, update 가 index_hl 로 저장)

    def index_daily(self, d, known):
        """{"코스피": [[날짜, 종가, 거래대금(원)], ...오래된 순]}. known: {"코스피": 오늘 지수 거래대금(원)}"""
        out, notes = {}, []
        for name, _, code in MARKETS:
            rows = self.s._rows(self.s._call("/api/dostk/chart", "ka20006",
                                             {"inds_cd": code, "base_dt": d.strftime("%Y%m%d")}, pages=2), "inds_dt_pole_qry")
            rows = sorted((r for r in rows if r.get("dt")), key=lambda r: r["dt"])[-300:]
            today = next((r for r in rows if r["dt"] == d.strftime("%Y%m%d")), None)
            unit = _unit(_num(today["trde_prica"]), known.get(name)) if today else None
            if unit is None:
                unit = 1e6
                notes.append(f"{name} 지수 일봉 거래대금 단위를 판정하지 못해 백만원으로 가정")
            # 업종 지수 가격은 소수점 2자리를 100배한 정수로 오는 경우가 있어 오늘 지수와 비교해 맞춤
            px_div = 1.0
            if today and known.get(name + "_close"):
                ratio = _num(today["cur_prc"]) / known[name + "_close"]
                px_div = 100.0 if 50 < ratio < 200 else 1.0
            out[name] = [[_ymd(r["dt"]), round(_num(r["cur_prc"]) / px_div, 2), int(_num(r["trde_prica"]) * unit)]
                         for r in rows]
            self.hl[name] = [[_ymd(r["dt"])] + [round(_num(r.get(k)) / px_div, 2) for k in ("open_pric", "high_pric", "low_pric")]
                             for r in rows]
        return out, notes

    def short_trend(self, code, d, pages=1):
        """종목별 공매도 추이(ka10014) → [[날짜, 종가, 공매도량, 공매도 비중%, 공매도 거래대금(원), 공매도 평균가], ...].
        오늘(d) 행은 장중·미확정일 수 있어 버리고 전날까지만 돌려줌. 1쪽 = 20거래일(2026-12-09 점검)."""
        rows = self.s._rows(self.s._call("/api/dostk/shsa", "ka10014",
                                         {"stk_cd": code, "strt_dt": (d - dt.timedelta(days=100 if pages > 1 else 45)).strftime("%Y%m%d"),
                                          "end_dt": d.strftime("%Y%m%d")}, pages=pages), "shrts_trnsn")
        today, out = d.strftime("%Y%m%d"), []
        for r in rows:
            x = str(r.get("dt") or "")
            if len(x) != 8 or x >= today:
                continue
            try:     # 공매도 거래대금은 천원 단위(229,637주 × 182,331원 ≈ 41,870,035천원으로 확인)
                out.append([_ymd(x), _num(r.get("close_pric")), int(_num(r.get("shrts_qty"))), round(_num(r.get("trde_wght")), 2),
                            int(_num(r.get("shrts_trde_prica")) * 1000), _num(r.get("shrts_avg_pric"))])
            except ValueError:
                continue
        return out

    def global_daily(self, have, pages=1):
        """해외 대용 ETF 일봉 {"QQQ": [[미국 거래일, 시가, 고가, 저가, 종가], ...오래된 순]}.
        have: 이미 저장된 값. 새로 받은 날짜만 덮어써 합친 뒤 GLOBAL_KEEP 일만 남김. 종목 하나가 실패해도 나머지는 계속."""
        us_today, us_closed = _us_session()
        out, notes = {}, []
        for code, ex, _label in GLOBAL:
            merged = {r[0]: r[1:] for r in have.get(code, [])}
            try:
                rows = self.s._rows(self.s._call("/api/us/chart", "usa06012",
                                                 {"stex_tp": ex, "stk_cd": code, "upd_stkpc_tp": "1", "exrt_appl_tp": "0"},
                                                 pages=pages), "result_list")
            except Exception as e:
                notes.append(f"해외 일봉 실패: {code} ({type(e).__name__})")
                rows = []
            for r in rows:
                d = str(r.get("dt") or "")
                if len(d) != 8 or d > us_today or (d == us_today and not us_closed):
                    continue        # 끝나지 않은 미국 거래일 값은 저장하지 않음
                try:
                    o, h, l, c = (round(_num(r.get(k)), 4) for k in ("open_pric", "high_pric", "low_pric", "cur_prc"))
                except ValueError:
                    continue
                if c > 0:
                    merged[_ymd(d)] = [o, h, l, c]
            out[code] = [[d] + v for d, v in sorted(merged.items())][-GLOBAL_KEEP:]
        return out, notes

    def flows_on(self, d):
        """기준일 d 의 {"코스피": {개인, 외국인, 기관(원), d: [FLOW_DETAIL 순서, 억원]}, ...}. KRX 기준(일별 시계열 일관성)."""
        res = {}
        for name, mk, code in MARKETS:
            rows = self.s._rows(self.s._call("/api/dostk/sect", "ka10051", {
                "mrkt_tp": mk, "amt_qty_tp": "0", "stex_tp": "1", "base_dt": d.strftime("%Y%m%d")}), "inds_netprps")
            r = next((x for x in rows if str(x.get("inds_cd", "")).startswith(code)), None)
            if r is None:
                return None
            e = 100_000_000
            res[name] = {"개인": int(_snum(r["ind_netprps"]) * e), "외국인": int(_snum(r["frgnr_netprps"]) * e),
                         "기관": int(_snum(r["orgn_netprps"]) * e)}
            if all(k in r for _, k in FLOW_DETAIL):   # 세부 칸이 빠진 응답이면 큰 세 묶음만 저장
                res[name]["d"] = [int(_snum(r[k])) for _, k in FLOW_DETAIL]
        return res

    def lending_series(self, d, days=200):
        rows = self.s._rows(self.s._call("/api/dostk/slb", "ka10068", {
            "all_tp": "1", "strt_dt": (d - dt.timedelta(days=days)).strftime("%Y%m%d"),
            "end_dt": d.strftime("%Y%m%d")}, pages=3), "dbrt_trde_trnsn")
        out = {}
        for r in rows:
            if r.get("dt") and _num(r.get("rmnd")) > 0:  # 당일 행은 공표 전이라 0
                out[_ymd(r["dt"])] = [int(_num(r["rmnd"])), int(_num(r["remn_amt"]) * 1_000_000),
                                      int(_snum(r.get("dbrt_trde_irds") or 0))]
        return [[k] + v for k, v in sorted(out.items())]

    def stock_list(self):
        """전 종목 {code: {name, shares, sector, market}} — 7일 캐시"""
        path = CACHE / "stocklist.json"
        if path.exists() and time.time() - path.stat().st_mtime < 7 * 86400:
            return load_json(path, {})
        m = {}
        for label, mk in (("코스피", "0"), ("코스닥", "10")):
            rows = self.s._rows(self.s._call("/api/dostk/stkinfo", "ka10099", {"mrkt_tp": mk}, pages=5), "list")
            for r in rows:
                if r.get("code"):
                    m[r["code"]] = {"name": r.get("name", ""), "shares": int(_num(r.get("listCount") or 0)),
                                    "sector": (r.get("upName") or "기타").strip() or "기타", "market": label,
                                    "state": r.get("state", "")}
        save_json(path, m)
        return m

    def all_prices(self):
        """전 종목 {code: (현재가, 등락률, 전일대비)} — ka20002 종합 업종"""
        out = {}
        for _, mk, code in MARKETS:
            rows = self.s._rows(self.s._call("/api/dostk/sect", "ka20002",
                                             {"mrkt_tp": mk, "inds_cd": code, "stex_tp": self.s.exchange}, pages=25),
                                "inds_stkpc")
            for r in rows:
                c = r["stk_cd"].split("_")[0]
                sig = r.get("pred_pre_sig")
                p = _snum(r.get("flu_rt") or 0)
                ch = _snum(r.get("pred_pre") or 0)
                if sig in ("4", "5"):
                    p, ch = -abs(p), -abs(ch)
                out[c] = (int(_num(r["cur_prc"])), p, int(ch))
        return out

    def basic(self, code):
        r = self.s._call("/api/dostk/stkinfo", "ka10001", {"stk_cd": code})[0]

        def f(k):
            v = str(r.get(k, "")).replace(",", "").replace("+", "").strip()
            try:
                return float(v) if v not in ("", "-") else None
            except ValueError:
                return None
        return {"per": f("per"), "pbr": f("pbr"), "roe": f("roe"), "eps": f("eps"), "bps": f("bps"),
                "mac": f("mac"), "hi250": f("250hgst"), "lo250": f("250lwst"), "for": f("for_exh_rt")}

    def closes(self, code, d):
        return [c for _, c, _ in self.s.history(code, d, n=260)]

    def closes_long(self, code, d):
        """{날짜: 수정종가} 약 3년. 캐시(CACHE/px/코드.json)가 짧으면 2페이지(약 1,200거래일), 아니면 1페이지만 받아 합침"""
        path = CACHE / "px" / f"{code}.json"
        px = load_json(path, {})
        pages = 2 if len(px) < 700 else 1
        rows = self.s._rows(self.s._call("/api/dostk/chart", "ka10081",
                                         {"stk_cd": code, "base_dt": d.strftime("%Y%m%d"), "upd_stkpc_tp": "1"}, pages=pages),
                            "stk_dt_pole_chart_qry")
        new = {_ymd(r["dt"]): int(_num(r["cur_prc"])) for r in rows if r.get("dt") and r.get("cur_prc")}
        if new and px:
            # 수정주가가 바뀌었으면(액면분할 등) 겹치는 날 비율로 옛 값 보정
            common = [k for k in new if k in px and px[k]]
            if common:
                k = max(common)
                ratio = new[k] / px[k]
                if abs(ratio - 1) > 0.01:
                    px = {a: round(b * ratio) for a, b in px.items()}
        px.update(new)
        cut = (d - dt.timedelta(days=1200)).isoformat()
        px = {a: b for a, b in sorted(px.items()) if a >= cut}
        save_json(path, px)
        return px

    def program_intraday(self, d):
        """프로그램 매매 분별 누적 순매수(백만원 → 원) {시장: [[시각, 전체, 차익, 비차익], ...]} — ka90005"""
        out = {}
        for name, code in (("코스피", "P00101"), ("코스닥", "P10102")):
            rows = self.s._rows(self.s._call("/api/dostk/mrkcond", "ka90005", {
                "date": d.strftime("%Y%m%d"), "amt_qty_tp": "1", "mrkt_tp": code, "min_tic_tp": "1", "stex_tp": "1"},
                pages=6), "prm_trde_trnsn")
            pts, bad = {}, []
            for r in rows:
                t = str(r.get("cntr_tm", "")).strip()
                t = t[8:12] if len(t) >= 12 else t[:4]   # 'HHMMSS' 또는 'YYYYMMDDHHMMSS' 둘 다 처리
                if len(t) == 4 and t.isdigit() and "0900" <= t <= "1535":
                    try:
                        pts[t] = [f"{t[:2]}:{t[2:]}", int(_snum(r.get("all_netprps")) * 1e6),
                                  int(_snum(r.get("dfrt_trde_netprps")) * 1e6), int(_snum(r.get("ndiffpro_trde_netprps")) * 1e6)]
                    except ValueError:
                        bad.append(r)
            if bad and not pts:  # 전부 실패하면 원본 1행을 메모에 남김(다음 수정용)
                raise ValueError(f"{name} 값 형식: " + json.dumps(bad[0], ensure_ascii=False)[:300])
            out[name] = [pts[k] for k in sorted(pts)]
        return out

    def investor_intraday(self, code):
        """대형주 장중 투자자 누적 순매수 [[시각, 외국인, 기관]] — ka10064(종목 단위, 개인 항목 없음). 금액 단위는 백만원으로 추정"""
        rows = self.s._rows(self.s._call("/api/dostk/chart", "ka10064", {
            "mrkt_tp": "000", "amt_qty_tp": "1", "trde_tp": "0", "stk_cd": code}, pages=3), "opmr_invsr_trde_chart")
        pts = {}
        for r in rows:
            t = str(r.get("tm", ""))[:4]
            if len(t) == 4 and t.isdigit() and "0900" <= t <= "1600":
                try:
                    pts[t] = [f"{t[:2]}:{t[2:]}", int(_snum(r.get("frgnr_invsr")) * 1e6), int(_snum(r.get("orgn")) * 1e6)]
                except ValueError:
                    pass
        return [pts[k] for k in sorted(pts)]


class MockMarket:
    """네트워크 없이 화면을 점검하기 위한 가짜 시계열(실제 시장과 무관)"""
    SECTORS = ["반도체", "전기전자", "금융", "운수장비", "화학", "제약", "서비스업", "철강금속", "유통", "건설", "기계", "통신"]

    def __init__(self, src):
        self.s = src
        import random
        self.r = random.Random(7)

    def _days(self, d, n):
        out, x = [], d
        while len(out) < n:
            if x.weekday() < 5:
                out.append(x)
            x -= dt.timedelta(days=1)
        return sorted(out)

    def index_daily(self, d, known):
        out = {}
        for name, base, amt in (("코스피", 3000.0, 12e12), ("코스닥", 900.0, 6e12)):
            px, rows = base * 0.8, []
            for x in self._days(d, 260):
                px *= 1 + self.r.uniform(-0.018, 0.02)
                rows.append([x.isoformat(), round(px, 2), int(amt * self.r.uniform(0.6, 1.5))])
            out[name] = rows
        return out, []

    def flows_on(self, d):
        r = self.r
        return {mk: {"개인": int(r.uniform(-1, 1) * 8e11), "외국인": int(r.uniform(-1, 1) * 9e11),
                     "기관": int(r.uniform(-1, 1) * 5e11), "d": [int(r.uniform(-1, 1) * 2000) for _ in FLOW_DETAIL]} for mk in ("코스피", "코스닥")}

    def lending_series(self, d, days=200):
        sh, out = 3.0e9, []
        for x in self._days(d - dt.timedelta(days=1), 120):
            net = int(self.r.uniform(-3e7, 4e7))
            sh += net
            out.append([x.isoformat(), int(sh), int(sh * 42000), net])
        return out

    def stock_list(self):
        m = {}
        for i in range(1, 361):
            code = f"{100000 + i * 7:06d}"[:-1] + "0"
            m[code] = {"name": f"샘플{i:03d}", "shares": int(1e8 / (i ** 0.9)) + 1_000_000,
                       "sector": self.SECTORS[i % len(self.SECTORS)], "market": "코스피" if i % 3 else "코스닥", "state": ""}
        m["005930"] = {"name": "삼성전자", "shares": 5_900_000_000, "sector": "전기전자", "market": "코스피", "state": ""}
        m["000660"] = {"name": "SK하이닉스", "shares": 728_000_000, "sector": "전기전자", "market": "코스피", "state": ""}
        return m

    def all_prices(self):
        out = {}
        for c in self.stock_list():
            p = round(self.r.gauss(0.5, 2.6), 2)
            px = int(self.r.uniform(5000, 300000))
            out[c] = (px, p, int(px * p / 100))
        out["005930"], out["000660"] = (70000, 1.1, 760), (140000, -1.2, -1700)
        return out

    def basic(self, code):
        per = round(self.r.uniform(-15, 45), 1)
        return {"per": per if abs(per) > 2 else None, "pbr": round(self.r.uniform(0.4, 4), 2),
                "roe": round(self.r.uniform(-10, 25), 1), "eps": 1000, "bps": 20000, "mac": None,
                "hi250": None, "lo250": None, "for": round(self.r.uniform(2, 50), 1)}

    def closes(self, code, d):
        return list(self.closes_long(code, d).values())[-260:]

    def closes_long(self, code, d):
        import random
        rr = random.Random(code)
        px, out = 10000.0, {}
        drift = rr.uniform(-0.0005, 0.0012)
        for x in self._days(d, 800):
            px *= 1 + drift + rr.uniform(-0.022, 0.022)
            out[x.isoformat()] = round(px)
        return out

    def program_intraday(self, d):
        out = {}
        for m in ("코스피", "코스닥"):
            v, a, b, pts = 0, 0, 0, []
            for i in range(0, 391, 5):
                t = 9 * 60 + i
                da, db = self.r.gauss(0, 2e9), self.r.gauss(3e8, 6e9)
                a, b = a + da, b + db
                pts.append([f"{t // 60:02d}:{t % 60:02d}", int(a + b), int(a), int(b)])
            out[m] = pts
        return out

    def investor_intraday(self, code):
        f, o, pts = 0, 0, []
        for i in range(0, 391, 5):
            t = 9 * 60 + i
            f += self.r.gauss(2e8, 3e9)
            o += self.r.gauss(-1e8, 2e9)
            pts.append([f"{t // 60:02d}:{t % 60:02d}", int(f), int(o)])
        return pts


def backend(src):
    # collect.py 가 직접 실행되면 모듈 이름이 __main__ 이라 isinstance 대신 클래스 이름으로 판별
    return MockMarket(src) if type(src).__name__ == "MockSource" else KiwoomMarket(src)


# ───────────────────────── 계산 ─────────────────────────
def rs_scores(closes_by_code):
    """IBD식 RS: 2×r63 + r126 + r189 + r252 (데이터가 짧으면 가능한 구간만), 백분위 1~99"""
    raw = {}
    for c, cl in closes_by_code.items():
        if len(cl) < 127:
            continue
        def ret(n):
            return cl[-1] / cl[-1 - n] - 1 if len(cl) > n and cl[-1 - n] else None
        parts = [(2, ret(63)), (1, ret(126)), (1, ret(189)), (1, ret(252))]
        parts = [(w, r) for w, r in parts if r is not None]
        raw[c] = {"score": sum(w * r for w, r in parts) / sum(w for w, _ in parts) * 5,
                  "r3": ret(63), "r6": ret(126), "r12": ret(252)}
    order = sorted(raw, key=lambda c: raw[c]["score"])
    n = len(order)
    for i, c in enumerate(order):
        raw[c]["rs"] = max(1, min(99, int(round((i + 1) / n * 99)))) if n else None
    return raw


def harmonic_per(items):
    """Σ시총 ÷ Σ(시총/PER), PER>0 만. (흑자 종목 기준 추정 PER, 표본 수)"""
    pos = [(cap, per) for cap, per in items if per and per > 0 and cap]
    if not pos:
        return None, 0
    return round(sum(c for c, _ in pos) / sum(c / p for c, p in pos), 2), len(pos)


def amount_stats(rows, today):
    """지수 거래대금: 오늘 vs 전일·1주(5)·1달(20)·6개월(120)·12개월(250) 최고(오늘 제외)"""
    past = [a for t, _, a in rows if t < today]
    tod = next((a for t, _, a in rows if t == today), None)
    if tod is None or not past:
        return None
    out = {"today": tod, "prev": past[-1]}
    for k, n in (("w1", 5), ("m1", 20), ("m6", 120), ("y1", 250)):
        out[k] = max(past[-n:])
    return out


# ───────────────────────── 회차마다 실행 ─────────────────────────
def short_wavg(rows, n=None):
    """가중평균 공매도가 = 공매도 거래대금 합 ÷ 공매도 수량 합 (최근 n거래일, None이면 기록 전체). 행 = SHORT_COLS 순서.
    공매도 '체결' 기준이라 상환된 물량을 모름 → 잔고 평단이 아니라 그 기간 공매도의 평균 단가."""
    r = rows[-n:] if n else rows
    q = sum(x[2] for x in r if x[2] and x[4])
    return round(sum(x[4] for x in r if x[2] and x[4]) / q, 1) if q else None


def update_short(mk, d, session, out_dir, heat, notes):
    """1차(noon) 회차에만 하루 한 번. 대상 = 오늘 시가총액 상위 SHORT_N + 한 번이라도 추적한 종목(상위에서 빠져도 계속 수집, 2026-12-21).
    종목별 전체 기록은 market/short/<코드>.json(보관 기한 없음, 기록이 60일보다 짧은 종목은 3쪽≈60거래일로 채움),
    short.json 은 화면 첫 로딩용 요약(최근 SHORT_SUM일 + 20·60일·전체 가중평균). 관심종목은 공개 파일에 넣지 않음(🔒 탭 목록 노출 방지)."""
    base = Path(out_dir) / "market"
    path, sdir = base / "short.json", base / "short"
    if not heat or not hasattr(mk, "short_trend") or session != "noon":   # 전부 실패해도 하루 최대 (종목 수 × 3)회
        return None
    sh = load_json(path, {})
    old = sh.get("data", {})                                 # 예전 short.json 에만 있던 기록은 종목 파일로 옮겨 이어감
    top = [(r[0], r[1]) for r in heat.get("rows", [])[:SHORT_N]]
    names = {**sh.get("names", {}), **dict(top)}
    tracked = sorted({f.stem for f in sdir.glob("*.json")} | set(old))
    codes = [c for c, _ in top] + [c for c in tracked if c not in dict(top)]
    fails, hists = 0, {}
    for code in codes:
        f = sdir / f"{code}.json"
        hist = load_json(f, {}).get("rows") or old.get(code) or []
        try:
            rows = mk.short_trend(code, d, pages=1 if len(hist) >= 60 else 3)   # 기록이 60일보다 짧으면 앞부분도 채움
        except Exception as e:
            fails += 1
            print(f"[경고] 공매도 추이 {code}: {type(e).__name__}", file=sys.stderr)
            rows = []
        m = {r[0]: r[1:] for r in hist}
        m.update({r[0]: r[1:] for r in rows})
        hist = [[k] + v for k, v in sorted(m.items())]
        if not hist:
            continue
        if rows or not f.exists():
            save_json(f, {"code": code, "name": names.get(code, code), "cols": SHORT_COLS, "rows": hist})
        hists[code] = hist
    if fails:
        notes.append(f"공매도 추이 실패 {fails}/{len(codes)}종목")
    save_json(path, {"updated": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
                     "basis": f"시가총액 상위 {SHORT_N}종목(히트맵 유니버스 순서) + 한 번 추적한 종목은 상위에서 빠져도 계속. 전날까지 확정치. 출처 키움 ka10014",
                     "cols": SHORT_COLS, "universe": [c for c, _ in top], "names": {c: names.get(c, c) for c in hists},
                     "avg": {c: {"a20": short_wavg(h, 20), "a60": short_wavg(h, 60), "all": short_wavg(h), "from": h[0][0], "n": len(h)} for c, h in hists.items()},
                     "data": {c: h[-SHORT_SUM:] for c, h in hists.items()}, "full": "market/short/<코드>.json"})
    return len(codes) - fails


def update(src, d, session, out_dir, idx, breadth, notes):
    """series.json 갱신 + 히트맵 유니버스 생성. 반환: (series 요약 dict, heat dict 또는 None)"""
    mk = backend(src)
    path = Path(out_dir) / "market" / "series.json"
    ser = load_json(path, {})
    ser.setdefault("index", {})
    ser.setdefault("flows", {})
    ser.setdefault("breadth", {})
    ser.setdefault("per", {})
    today = d.isoformat()
    log = []

    def safe(label, fn, default=None):
        try:
            return fn()
        except Exception as e:
            notes.append(f"수집 실패: {label} ({type(e).__name__})")
            print(f"[경고] {label} 실패: {e}", file=sys.stderr)
            return default

    # 1) 지수 일봉
    known = {}
    for i in idx:
        known[i["name"]] = i["amount"]
        known[i["name"] + "_close"] = i["close"]
    got = safe("지수 일봉", lambda: mk.index_daily(d, known))
    if got:
        ser["index"], n2 = got
        notes.extend(n2)
        if getattr(mk, "hl", None):
            ser["index_hl"] = mk.hl          # {"코스피": [[날짜, 시가, 고가, 저가], ...]} (index 와 같은 날짜 순서)

    # 1-2) 해외 대용 ETF 일봉: 1차(12:00) 회차에 하루 한 번. 비어 있으면 어느 회차든 3쪽(약 300일)으로 처음 채움
    ser.setdefault("global", {})
    first = not any(ser["global"].values())
    if hasattr(mk, "global_daily") and (session == "noon" or first):
        got = safe("해외 일봉", lambda: mk.global_daily(ser["global"], pages=3 if first else 1))
        if got:
            ser["global"], n3 = got
            notes.extend(n3)

    # 2) 상승·하락 종목 수 (ADR 용, 오늘 값 덮어쓰기). 처음에는 이미 저장된 날짜 파일에서 채움
    for f in sorted(Path(out_dir).glob("20*.json")):
        if f.stem in ser["breadth"] or f.stem >= today:
            continue
        dd = load_json(f, {})
        sn = (dd.get("sessions") or {}).get("close") or (dd.get("sessions") or {}).get(dd.get("latest") or "", {})
        b0 = (sn or {}).get("breadth")
        if b0:
            ser["breadth"][f.stem] = {m: [b["up"], b["down"], b["flat"]] for m, b in b0.items()}
    if breadth:
        ser["breadth"][today] = {m: [b["up"], b["down"], b["flat"]] for m, b in breadth.items()}

    # 3) 투자자별 일별 순매수: 오늘(KRX 정규장 마감 이후 회차) + 과거 백필(없는 날짜, 세부 칸이 없는 날짜)
    if session in ("close", "nxt"):
        full = lambda v: bool(v) and all("d" in m for m in v.values())
        f = safe("투자자 일별(오늘)", lambda: mk.flows_on(d))
        if f:
            ser["flows"][today] = f
        if full(f):
            ser["flowsCols"] = [n for n, _ in FLOW_DETAIL]
        # 오늘 응답에 세부 칸이 없으면 예전처럼 빈 날짜만 채움(같은 날짜를 매일 다시 묻지 않게)
        need = (lambda x: not full(ser["flows"].get(x))) if full(f) else (lambda x: x not in ser["flows"])
        days = [r[0] for r in ser["index"].get("코스피", [])][-FLOW_BACKFILL_DAYS:]
        missing = [x for x in days if x < today and need(x)]
        if missing:
            done, same, moved = 0, 0, 0
            for x in list(reversed(missing))[:FLOW_FILL_PER_RUN]:  # 최근부터
                v = safe(f"투자자 일별 {x}", lambda x=x: mk.flows_on(dt.date.fromisoformat(x)))
                if not v or (full(f) and not full(v)):
                    break
                if not any(m.get(w) for m in v.values() for w in ("개인", "외국인", "기관")):  # 조회 가능한 기간 밖이면 0만 옴 → 옛 값을 0으로 덮지 않고 중단
                    break
                if f and v == f:  # 기준일이 무시되고 오늘 값이 오면 저장하지 않고 중단
                    same += 1
                    if same >= 2:
                        notes.append("ka10051 기준일자 지정이 반영되지 않아 과거 수급 백필을 중단했습니다.")
                        break
                    continue
                old = ser["flows"].get(x)
                if old and any(old[m].get(w) != v[m].get(w) for m in v if m in old for w in ("개인", "외국인", "기관")):
                    moved += 1    # 예전에 받아 둔 값과 지금 확정치가 다른 날(새 값으로 바꿈)
                ser["flows"][x] = v
                done += 1
            log.append(f"투자자 일별 백필 {done}일(남은 {max(0, len(missing) - done)}일, 값이 바뀐 날 {moved}일)")

    # 4) 대차잔고 추이
    lend = safe("대차잔고 추이", lambda: mk.lending_series(d))
    if lend:
        ser["lending"] = lend

    # 5) 히트맵·RS 유니버스
    heat = safe("히트맵 유니버스", lambda: build_universe(mk, d, session, out_dir, log))
    if heat:
        for m, v in heat["indexPer"].items():
            if v["per"]:
                ser["per"].setdefault(today, {})[m] = v["per"]

    # 6) 공매도 추이(시총 상위 SHORT_N) → data/market/short.json (series.json 과 분리)
    safe("공매도 추이", lambda: update_short(mk, d, session, out_dir, heat, notes))

    # 오래된 키 정리(1년 반)
    cut = (d - dt.timedelta(days=550)).isoformat()
    for key in ("flows", "breadth", "per", "nh", "nl"):
        if key in ser:
            ser[key] = {k: v for k, v in sorted(ser[key].items()) if k >= cut}
    ser["updated"] = dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    save_json(path, ser)

    stats = {m: amount_stats(rows, today) for m, rows in ser["index"].items()}
    if log:
        print(" · ".join(log))
    return {"stats": stats, "lendingLast": (ser.get("lending") or [None])[-1]}, heat


def build_universe(mk, d, session, out_dir, log):
    """시총 상위 N 종목. 무거운 PER·RS 계산은 2차(close) 또는 캐시가 없을 때만, 나머지 회차는 가격만 갱신."""
    cache_path = CACHE / "universe.json"
    cache = load_json(cache_path, {})
    full = session == "close" or not cache.get("basics")  # 2차에 무겁게 1번, 나머지 회차는 캐시 재사용
    lst = mk.stock_list()
    prices = mk.all_prices()
    rows = []
    for code, (px, p, ch) in prices.items():
        info = lst.get(code)
        if not info or not px or not is_common(code, info["name"]) or "정지" in info.get("state", ""):
            continue
        rows.append({"code": code, "name": info["name"], "market": info["market"], "sector": info["sector"],
                     "price": px, "pct": p, "chg": ch, "cap": px * info["shares"]})
    rows.sort(key=lambda r: -r["cap"])
    rows = rows[:UNIVERSE_N]

    if full:
        t0 = time.time()
        basics, closes = {}, {}
        for r in rows:
            try:
                basics[r["code"]] = mk.basic(r["code"])
            except Exception as e:
                print(f"[경고] 기본정보 {r['name']}: {e}", file=sys.stderr)
            try:
                closes[r["code"]] = list(mk.closes_long(r["code"], d).values())[-260:]
            except Exception as e:
                print(f"[경고] 일봉 {r['name']}: {e}", file=sys.stderr)
        rs = rs_scores(closes)
        cache = {"date": d.isoformat(), "session": session, "basics": basics,
                 "rs": {c: {k: (round(v, 4) if isinstance(v, float) else v) for k, v in x.items()} for c, x in rs.items()}}
        log.append(f"유니버스 {len(rows)}종목 PER·RS 계산 {time.time() - t0:.0f}초")
    cache["rows"] = [r["code"] for r in rows]
    cache["shares"] = {r["code"]: lst[r["code"]]["shares"] for r in rows}
    cache["market"] = {r["code"]: r["market"] for r in rows}
    save_json(cache_path, cache)

    basics, rs = cache.get("basics", {}), cache.get("rs", {})
    out = []
    for r in rows:
        b, x = basics.get(r["code"], {}), rs.get(r["code"], {})
        out.append([r["code"], r["name"], r["market"], r["sector"], round(r["cap"] / 1e8), r["pct"],
                    b.get("per"), b.get("pbr"), b.get("roe"), x.get("rs"), r["price"], r["chg"],
                    None if x.get("r3") is None else round(x["r3"] * 100, 1),
                    None if x.get("r12") is None else round(x["r12"] * 100, 1)])
    # 업종·지수 PER(추정)
    sector_per, index_per = {}, {}
    for m in ("코스피", "코스닥"):
        sub = [o for o in out if o[2] == m]
        per, n = harmonic_per([(o[4], o[6]) for o in sub])
        index_per[m] = {"per": per, "n": n, "of": len(sub)}
        for sec in sorted({o[3] for o in sub}):
            ss = [o for o in sub if o[3] == sec]
            p2, n2 = harmonic_per([(o[4], o[6]) for o in ss])
            sector_per[f"{m}|{sec}"] = {"per": p2, "n": n2, "of": len(ss)}
    heat = {"date": d.isoformat(), "session": session, "asof": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
            "metaDate": cache.get("date"),
            "cols": ["code", "name", "market", "sector", "cap억", "pct", "per", "pbr", "roe", "rs", "price", "chg", "r3", "r12"],
            "rows": out, "sectorPer": sector_per, "indexPer": index_per,
            "note": "PER·RS 는 " + str(cache.get("date")) + " 2차(17:30) 기준. 업종·지수 PER 은 흑자 종목만으로 계산한 추정치."}
    save_json(Path(out_dir) / "heat" / f"{d.isoformat()}.json", heat)
    return heat


def rs_top(heat, n=15):
    """RS 상위 n (RS 같으면 3개월 수익률 순)"""
    if not heat:
        return []
    rows = [r for r in heat["rows"] if r[9] is not None]
    rows.sort(key=lambda r: (-r[9], -(r[12] or 0)))
    return [{"code": r[0], "name": r[1], "market": r[2], "sector": r[3], "price": r[10], "pct": r[5], "chg": r[11],
             "amount": 0, "rs": r[9], "r3": r[12], "r12": r[13], "per": r[6]} for r in rows[:n]]


# ───────────────────────── v5: DART 재무(TTM·연환산 PER), 지수 PER 3년, 장중 흐름, 신고가 기록 ─────────────────────────
def fin_update(src, d, session, out_dir, heat, extra, notes):
    """extra: {종목코드: {"price":..,"market":..}} (오늘 목록 종목). 반환 {종목코드: {ttmPer, annPer, finPeriod, ...}}
    DART 조회는 2차(close)에서만, 다른 회차는 캐시로 계산. 지수 PER 3년 시계열도 2차에서 다시 계산."""
    import dartfin
    mock = type(src).__name__ == "MockSource"
    key = os.environ.get("DART_API_KEY", "").strip()
    if not (key or mock):
        return {}
    dart = None
    if not mock:
        import dart as dart_mod
        dart = dart_mod.Dart(key)
    ucache = load_json(CACHE / "universe.json", {})
    shares, market_of = dict(ucache.get("shares", {})), dict(ucache.get("market", {}))
    codes = list(dict.fromkeys(list(shares) + list(extra)))
    corp_of = {}
    for c in codes:
        cc = ("C" + c) if mock else dart.corp_code(c)
        if cc:
            corp_of[c] = cc

    class _NoFetch(dartfin.Fin):  # 2차가 아니면 캐시만 읽음(캐시 파일은 건드리지 않음)
        def period(self, year, reprt, corps, today, refresh_days=1):
            return dartfin._load(self._path(year, reprt), {}).get("data", {})
    fin = (dartfin.Fin(dart, mock) if session == "close" or mock else _NoFetch(dart, mock))
    seqs_cc = dartfin.build(fin, corp_of, d)
    seqs = {c: seqs_cc.get(cc, []) for c, cc in corp_of.items()}

    # 종목별 PER 3종
    lst = None
    metrics = {}
    for c in codes:
        price = (extra.get(c) or {}).get("price")
        sh = shares.get(c)
        if (price is None or sh is None) and heat:
            r = next((x for x in heat["rows"] if x[0] == c), None)
            if r:
                price, sh = price or r[10], sh or (r[4] * 1e8 / r[10] if r[10] else None)
        if sh is None:
            if lst is None:
                lst = load_json(CACHE / "stocklist.json", {}) if not mock else backend(src).stock_list()
            sh = (lst.get(c) or {}).get("shares")
        if price and sh:
            m = dartfin.stock_metrics(seqs.get(c, []), price * sh)
            if m:
                metrics[c] = m
    if heat:  # 히트맵 행에 덧붙여 저장(화면의 종목 팝업이 사용)
        if "ttmPer" not in heat["cols"]:
            heat["cols"] += ["ttmPer", "annPer", "finPeriod"]
            for r in heat["rows"]:
                m = metrics.get(r[0], {})
                r += [m.get("ttmPer"), m.get("annPer"), m.get("finPeriod")]
        save_json(Path(out_dir) / "heat" / f"{d.isoformat()}.json", heat)

    # 지수 PER 3년 (2차 또는 아직 없을 때)
    path = Path(out_dir) / "market" / "series.json"
    ser = load_json(path, {})
    if session == "close" or not ser.get("perLong") or mock:
        px = {c: load_json(CACHE / "px" / f"{c}.json", {}) for c in shares} if not mock else \
             {c: backend(src).closes_long(c, d) for c in shares}
        long = dartfin.index_per_series({c: seqs.get(c, []) for c in shares}, px, shares, market_of,
                                        (d - dt.timedelta(days=365 * 3)).isoformat())
        long["method"] = ("DART 분기 실적 TTM 순이익(공시 기한 이후 반영) · 현재 시총 상위 300 · 적자 제외 · "
                          "주식수는 현재값 → 추정치")
        long["updated"] = d.isoformat()
        ser["perLong"] = long
        save_json(path, ser)
        if dart:
            print(f"DART 분기 실적 호출 {fin.calls}회 · 지수 PER {len(long['dates'])}일 계산")
    return metrics


def intraday(src, d, notes):
    """3차(20:00)·2차(17:30)에서: 프로그램 매매 분별 + 삼성전자·SK하이닉스 외국인·기관 장중 흐름"""
    mk = backend(src)
    out = {}
    try:
        out["program"] = mk.program_intraday(d)
    except Exception as e:
        notes.append(f"수집 실패: 프로그램 매매 장중 ({type(e).__name__}: {str(e)[:200]})")
    big = {}
    for code, name in (("005930", "삼성전자"), ("000660", "SK하이닉스")):
        try:
            big[name] = mk.investor_intraday(code)
        except Exception as e:
            notes.append(f"수집 실패: {name} 장중 수급 ({type(e).__name__})")
    if big:
        out["big"] = big
    # 시장 전체 투자자별 장중 누적(flow_tick.py 가 10분마다 쌓은 파일) → [[시각, 개인, 외국인, 기관]]
    try:
        fp = CACHE / "flows" / f"{d.isoformat()}.json"
        if fp.exists():
            mf = json.loads(fp.read_text(encoding="utf-8"))
            if any(len(v) >= 2 for v in mf.values()):
                out["market"] = mf
    except Exception as e:
        notes.append(f"수집 실패: 시장 장중 수급 파일 ({type(e).__name__})")
    return out


def highs_history(out_dir, d, nh_codes, nl_codes):
    """52주 신고가·신저가 종목 기록을 series.json 에 쌓고, 종목별 최근 20·60거래일 등장 횟수와 연속일을 계산"""
    path = Path(out_dir) / "market" / "series.json"
    ser = load_json(path, {})
    for key in ("nh", "nl"):
        ser.setdefault(key, {})
    for f in sorted(Path(out_dir).glob("20*.json")):  # 처음에는 저장된 날짜 파일(상위 12개만)로 채움
        if f.stem in ser["nh"] or f.stem >= d.isoformat():
            continue
        dd = load_json(f, {})
        sn = (dd.get("sessions") or {}).get(dd.get("latest") or "", {})
        ind = (sn or {}).get("indicators") or {}
        if ind.get("newHigh"):
            ser["nh"][f.stem] = [x["code"] for x in ind["newHigh"].get("all", ind["newHigh"].get("top", []))]
        if ind.get("newLow"):
            ser["nl"][f.stem] = [x["code"] for x in ind["newLow"].get("all", ind["newLow"].get("top", []))]
    ser["nh"][d.isoformat()] = nh_codes
    ser["nl"][d.isoformat()] = nl_codes
    save_json(path, ser)

    def counts(key, codes):
        days = sorted(ser[key])
        res = {}
        for c in codes:
            c20 = sum(1 for x in days[-20:] if c in ser[key][x])
            c60 = sum(1 for x in days[-60:] if c in ser[key][x])
            streak = 0
            for x in reversed(days):
                if c in ser[key][x]:
                    streak += 1
                else:
                    break
            res[c] = {"c20": c20, "c60": c60, "streak": streak}
        return res, len(days)
    a, na = counts("nh", nh_codes)
    b, nb = counts("nl", nl_codes)
    return a, b, na
