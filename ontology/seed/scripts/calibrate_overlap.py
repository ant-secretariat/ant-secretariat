"""경쟁 관계 겹침 경계 보정 — 시장 효과를 뺀 주가 동조로 겹침 등급 경계를 찾는다 (2026-12-09, SOURCES.md 6절).

    python -X utf8 ontology/seed/scripts/calibrate_overlap.py [--start 2023-10-23] [--end 2026-12-03] [--weekly]

- 논리: 진짜 동종·경쟁 기업은 시장 효과를 뺀 수익률이 같이 움직인다(Lee·Ma·Wang 2015 JFE, Kaustia·Rantala 2021
  JFQA). 그래서 겹침 등급 경계는 이 동조가 달라지는 지점에 둔다.
- 잔차 수익률: 종목 로그수익률을 소속 시장 지수(KOSPI 1001, KOSDAQ 2001)에 회귀한 나머지. 쌍의 동조 = 잔차 상관.
- 겹침 = competitor_review.csv의 share_a_pct·share_b_pct 중 작은 값(2025 사업보고서 부문 비중). 두 값이 다 있는 쌍만 쓴다.
- 경계 탐색: t를 10–90%로 옮기며 "상관 ~ 1[겹침 ≥ t] + 금융업 여부"를 최소제곱으로 맞추고 R²가 가장 큰 t를 고른다.
  부트스트랩으로 t의 90% 구간을 낸다.
- 읽기만 한다. DB 주소는 환경변수(backend/.env, data-pipeline/.env)에서 읽고 출력하지 않는다.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import numpy as np

SEED = Path(__file__).resolve().parents[1]
ROOT = SEED.parents[1]
REVIEW = SEED / "competitor_review.csv"
FIN_WORDS = ("금융", "은행", "증권", "보험")
MARKET_INDEX = {"KOSPI": "1001", "KOSDAQ": "2001"}


def residuals(returns: np.ndarray, market: np.ndarray) -> np.ndarray:
    """시장모형 잔차. returns·market은 같은 길이, NaN이 있는 날은 NaN으로 남긴다."""
    ok = ~(np.isnan(returns) | np.isnan(market))
    out = np.full_like(returns, np.nan)
    if ok.sum() < 30:
        return out
    slope, intercept = np.polyfit(market[ok], returns[ok], 1)
    out[ok] = returns[ok] - (slope * market[ok] + intercept)
    return out


def fit_r2(y: np.ndarray, *columns: np.ndarray) -> tuple[float, float]:
    """y ~ 1 + columns 최소제곱. (R², 첫 열 계수)."""
    x = np.column_stack([np.ones(len(y)), *columns])
    beta, *_ = np.linalg.lstsq(x, y, rcond=None)
    resid = y - x @ beta
    return 1 - resid @ resid / ((y - y.mean()) @ (y - y.mean())), beta[1]


def best_break(overlap: np.ndarray, corr: np.ndarray, fin: np.ndarray, lo: int = 10, hi: int = 90,
               min_group: int = 8) -> tuple[int, float, float]:
    """R²가 가장 큰 경계 t. (t, R², 경계 위아래 상관 차이)."""
    best = (lo, -1.0, 0.0)
    for t in range(lo, hi + 1):
        above = (overlap >= t).astype(float)
        if above.sum() < min_group or (1 - above).sum() < min_group:
            continue
        r2, effect = fit_r2(corr, above, fin)
        if r2 > best[1]:
            best = (t, r2, effect)
    return best


def load_returns(start: str, end: str, weekly: bool):
    import pandas as pd
    from dotenv import load_dotenv
    load_dotenv(ROOT / "backend" / ".env")
    load_dotenv(ROOT / "data-pipeline" / ".env")
    sys.path.insert(0, str(ROOT / "data-pipeline"))
    from crawling.db.postgres import connect
    with connect() as connection:
        connection.read_only = True
        prices = connection.execute(
            "select p.ticker, p.trade_date, p.close from price_data p join companies c using (ticker) "
            "where c.is_core and p.trade_date between %s and %s", (start, end)).fetchall()
        index = connection.execute("select index_code, trade_date, close from index_daily "
                                   "where trade_date between %s and %s", (start, end)).fetchall()
        market = dict(connection.execute("select ticker, market from companies where is_core").fetchall())
    p = pd.DataFrame(prices, columns=["t", "d", "c"]).pivot(index="d", columns="t", values="c")
    i = pd.DataFrame(index, columns=["t", "d", "c"]).pivot(index="d", columns="t", values="c")
    p.index = pd.to_datetime(p.index); i.index = pd.to_datetime(i.index)
    if weekly:
        p, i = p.resample("W-FRI").last(), i.resample("W-FRI").last()
    r, m = np.log(p).diff(), np.log(i).diff().reindex(p.index)
    resid = {t: residuals(r[t].to_numpy(), m[MARKET_INDEX.get(market.get(t), "1001")].to_numpy()) for t in r.columns}
    return pd.DataFrame(resid, index=r.index)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--start", default="2023-10-23")
    ap.add_argument("--end", default="2026-12-03")
    ap.add_argument("--weekly", action="store_true")
    ap.add_argument("--bootstrap", type=int, default=500)
    a = ap.parse_args(argv)
    corr = load_returns(a.start, a.end, a.weekly).corr(min_periods=30 if a.weekly else 200)
    with REVIEW.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    pairs = []
    for r in rows:
        x, y = r["ticker_a"], r["ticker_b"]
        if x not in corr or y not in corr or np.isnan(corr.loc[x, y]):
            continue
        code = r["note"].split()[0] if r["note"] else ""
        shares = [float(s) for s in (r["share_a_pct"], r["share_b_pct"]) if s]
        fin = any(w in r["kind_industry_a"] + r["kind_industry_b"] for w in FIN_WORDS)
        pairs.append((code, corr.loc[x, y], min(shares) if len(shares) == 2 else None, float(fin)))
    upper = corr.where(np.triu(np.ones(corr.shape, dtype=bool), 1)).stack().to_numpy()
    print(f"기간 {a.start}–{a.end} {'주간' if a.weekly else '일간'}, 전체 {len(upper)}쌍 잔차상관 중앙값 {np.median(upper):.3f}, "
          f"상위 2.05% {np.percentile(upper, 97.95):.3f}")
    for code in sorted({p[0] for p in pairs}):
        c = [p[1] for p in pairs if p[0] == code]
        print(f"  {code}: {len(c)}쌍 중앙값 {np.median(c):.3f}")
    known = [p for p in pairs if p[2] is not None]
    ov, cr, fin = (np.array([p[i] for p in known]) for i in (2, 1, 3))
    t, r2, effect = best_break(ov, cr, fin)
    rng = np.random.default_rng(0)
    boot = [best_break(ov[s], cr[s], fin[s])[0] for s in (rng.integers(0, len(ov), len(ov)) for _ in range(a.bootstrap))]
    print(f"겹침 비중 있는 {len(known)}쌍: 최적 경계 {t}% (R² {r2:.3f}, 위아래 상관 차이 {effect:+.3f}), "
          f"부트스트랩 90% 구간 {np.percentile(boot, 5):.0f}–{np.percentile(boot, 95):.0f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
