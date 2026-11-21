"""
scripts/backfill_prices.py
──────────────────────────
일봉 DB(market_prices)를 새 출처 기준으로 한 번에 맞춘다.

    # 개발 브랜치 (backend/.env 의 DATABASE_URL, site_settings.db_role = "dev" 필요)
    python -m backend.scripts.backfill_prices --target dev

    # 운영 — DATABASE_URL 을 운영 값으로 이 프로세스에만 넘기고, 확인 플래그를 준다
    DATABASE_URL="$(gcloud secrets versions access latest --secret=DATABASE_URL ...)" \\
        python -m backend.scripts.backfill_prices --target prod --yes-production

하는 일:
  1. 보관 기간(5년)을 넘긴 행 삭제 (모든 시장)
  2. FMP·국채 경로 티커(미국 주식·ETF·지수·암호화폐·환율 등) — DB 에 있는 것 전부와
     S&P 500 유니버스 — 를 price_source.refresh_prices 로 맞춘다. yfinance 로
     쌓인 값은 겹친 날짜가 달라 5년치로 교체되고, 2년만 있던 종목은 5년으로 깊어진다.
     한국·yfinance 경로 티커는 건드리지 않는다 (평소 수집기가 그대로 돈다).

수집기(Cloud Scheduler)도 같은 일을 20분마다 조금씩 하지만, 한 번에 맞춰 두면
배포 직후 화면이 옛 값과 새 값을 섞어 보여 주는 구간이 없다.

**대상 DB 를 두 번 확인한다.** --target dev 는 붙은 DB 에 dev 표식이 있어야 하고,
--target prod 는 표식이 **없어야** 하며 --yes-production 이 있어야 한다. 의도와
연결이 어긋나면 아무것도 하지 않는다.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time

import backend.db as db


def _check_target(target: str, yes_prod: bool) -> bool:
    with db.get_conn() as conn:
        host = conn.info.host
        role = db.db_role(conn)
    print(f"▸ 붙은 곳: {host} (db_role={role!r})", flush=True)
    if target == "dev" and role != "dev":
        print("✗ --target dev 인데 이 DB 에는 dev 표식이 없다 — 중단", file=sys.stderr)
        return False
    if target == "prod":
        if role == "dev":
            print("✗ --target prod 인데 dev 표식이 있는 DB 다 — 중단", file=sys.stderr)
            return False
        if not yes_prod:
            print("✗ 운영 DB 다. --yes-production 을 줘야 진행한다", file=sys.stderr)
            return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", choices=["dev", "prod"], required=True)
    ap.add_argument("--yes-production", action="store_true")
    ap.add_argument("--chunk", type=int, default=40)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(name)s: %(message)s")
    from backend.services import fmp, price_source as ps
    from backend.services.trading_signals import get_sp500_universe

    if not fmp.enabled():
        print("✗ FMP_API_KEY 가 없다", file=sys.stderr)
        return 1
    if not db.init_pool(1, 4):
        print("✗ DB 에 붙지 못했다", file=sys.stderr)
        return 1
    if not _check_target(args.target, args.yes_production):
        return 1

    cutoff = ps.retention_cutoff()
    from backend.db import market_cache as mc
    n = mc.purge_old_prices(cutoff)
    print(f"▸ 보관 기간 정리: {cutoff} 이전 {n}행 삭제", flush=True)
    if n is None:
        return 1

    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT ticker FROM market_prices")
            in_db = [r[0] for r in cur.fetchall()]
    targets = sorted({t for t in in_db + list(get_sp500_universe()) if ps.route(t)[0] != "yf"})
    print(f"▸ FMP 경로 대상 {len(targets)}종목 (DB {len(in_db)}종목 중)", flush=True)

    total = {"written": 0, "replaced": 0, "failed": {}}
    t0 = time.time()
    for i in range(0, len(targets), args.chunk):
        chunk = targets[i:i + args.chunk]
        res = ps.refresh_prices(chunk, period="5y")
        total["written"] += res["written"]
        total["replaced"] += len(res["replaced"])
        total["failed"].update(res["failed"])
        print(f"  {i + len(chunk)}/{len(targets)} · 저장 {res['written']}셀 · 교체 "
              f"{len(res['replaced'])} · 실패 {len(res['failed'])} · {time.time() - t0:.0f}s",
              flush=True)

    print(f"✓ 완료: 저장 {total['written']}셀, 5년치 교체 {total['replaced']}종목, "
          f"실패 {len(total['failed'])}종목")
    for t, why in list(total["failed"].items())[:20]:
        print(f"  ✗ {t}: {why[:140]}")
    db.close_pool()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
