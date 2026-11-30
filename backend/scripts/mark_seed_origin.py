"""
scripts/mark_seed_origin.py
───────────────────────────
개발 DB 의 등록 시드 행 중 **표식이 'user' 로 잘못 남은 것**을 origin='seed' 로 고친다 (1회용, 멱등).

    python -m backend.scripts.mark_seed_origin            # 무엇을 고칠지 보여 주기만 한다
    python -m backend.scripts.mark_seed_origin --apply    # 고친다

왜 필요한가
    `trade_log.origin` 칸이 생긴 뒤(2026-11-27) `origin='seed'` 가 생기기 전까지의 짧은 동안,
    /setup 의 시드 입금과 그 입금이 함께 치른 이른 매수는 origin='user' 로 기록됐다. 지금 코드는
    표식이 있으면 표식만 믿는다(`routers/portfolio._is_seed_row` · `_is_early_buy`) — 그 행들은
    '사용자가 같은 메모를 쓴 보통 입금·매수' 로 읽혀, 이른 매수를 지워도 시드 입금이 원래대로
    돌아오지 않는다 (유령 현금). 표식이 없는(NULL) 옛 행은 메모로 판정하므로 손대지 않는다.

무엇을 고치나 (전부 origin='user' 인 행만)
    · 시드 입금 — CASH DEPOSIT, 메모가 '포트폴리오 등록' 으로 시작. 사용자·시장마다 **가장 먼저
      기록된 한 건**만, 그리고 그 사용자·시장에 이미 시드 입금이 없을 때만 — origin='seed' 입금이든
      표식 없는(NULL) 옛 시드 입금(메모로 판정)이든. 있으면 남은 'user' 행은 사용자가 쓴 입금이다.
    · 이른 매수 — ADD (현금 아님), 메모에 '최초 입금에 포함', 그리고 **매수일이 그 사용자·시장
      시드 입금의 원래 입금일보다 이르다** (메모의 '(원래 입금 YYYY-MM-DD · …)', 없으면 입금일).
      시드 입금(고쳐지는 것 · 이미 seed · 옛 NULL)이 있는 사용자·시장의 것만.
    · 기록 시각 — origin='seed' 가 처음 기록된 시각(DB 에서 읽는다, `--before` 로 바꿀 수 있다)보다
      앞. 그 뒤의 'user' 행은 새 코드가 쓴 것이라 사용자 입력이다.

거부 (모르면 닫는다 — CLAUDE.md §2.3)
    · 붙은 DB 의 `site_settings.db_role` 이 "dev" 가 아니면 (운영 DB 에는 그 표식이 없다).
    · 시각 상한을 정할 수 없으면 (seed 행이 하나도 없고 `--before` 도 없으면).

여러 번 돌려도 같다 — 고친 행은 더는 'user' 가 아니다.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime

import backend.db as db          # import 시 backend/.env 를 load_dotenv 한다

SEED_MEMO = "포트폴리오 등록"       # routers/portfolio._SEED_MEMO
EARLY_TAG = "최초 입금에 포함"      # routers/portfolio._EARLY_TAG


def _refuse(msg: str) -> int:
    print(f"✗ {msg}", file=sys.stderr)
    return 1


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def find_targets(cur, before: datetime, user_id: "str | None" = None) -> list[tuple]:
    """고칠 행 [(id, user_id, market, ticker, trade_type, memo, created_at)] — 위 규칙 그대로.
    `user_id` 를 주면 그 사용자의 행만."""
    seed_like = _like_escape(SEED_MEMO) + "%"
    tag_like = "%" + _like_escape(EARLY_TAG) + "%"
    cur.execute(
        r"""
        WITH has_seed AS (            -- 이미 시드 입금이 있는 사용자·시장: 표식 seed, 또는 표식 없는 옛 시드
            SELECT DISTINCT ON (user_id, market) id, user_id, market, trade_date, memo
              FROM trade_log
             WHERE UPPER(ticker) = 'CASH' AND UPPER(trade_type) = 'DEPOSIT'
               AND (origin = 'seed' OR (origin IS NULL AND memo LIKE %(seed)s ESCAPE '\'))
             ORDER BY user_id, market, (origin = 'seed') DESC, id
        ),
        dep AS (
            SELECT DISTINCT ON (user_id, market) id, user_id, market, trade_date, memo
              FROM trade_log
             WHERE origin = 'user' AND UPPER(ticker) = 'CASH' AND UPPER(trade_type) = 'DEPOSIT'
               AND memo LIKE %(seed)s ESCAPE '\' AND created_at < %(before)s
             ORDER BY user_id, market, created_at, id
        ),
        fix_dep AS (
            SELECT d.* FROM dep d
             WHERE NOT EXISTS (SELECT 1 FROM has_seed s WHERE s.user_id = d.user_id AND s.market = d.market)
        ),
        seed AS (                     -- 사용자·시장의 시드 입금과 그 원래 입금일
            SELECT user_id, market,
                   COALESCE(substring(memo from '원래 입금 ([0-9]{4}-[0-9]{2}-[0-9]{2})')::date,
                            trade_date) AS orig_date
              FROM (SELECT * FROM fix_dep UNION ALL SELECT * FROM has_seed) x
        )
        SELECT t.id, t.user_id, t.market, t.ticker, t.trade_type, t.memo, t.created_at
          FROM trade_log t
         WHERE t.id IN (SELECT id FROM fix_dep)
            OR (t.origin = 'user' AND UPPER(t.trade_type) = 'ADD' AND UPPER(t.ticker) <> 'CASH'
                AND t.memo LIKE %(tag)s ESCAPE '\' AND t.created_at < %(before)s
                AND EXISTS (SELECT 1 FROM seed s WHERE s.user_id = t.user_id AND s.market = t.market
                                                   AND t.trade_date < s.orig_date))
         ORDER BY t.created_at, t.id
        """,
        {"seed": seed_like, "tag": tag_like, "before": before},
    )
    rows = cur.fetchall()
    return [r for r in rows if user_id is None or r[1] == user_id]


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--apply", action="store_true", help="실제로 고친다 (없으면 보여 주기만)")
    ap.add_argument("--before", help="이 시각(ISO 8601, 시간대 포함) 앞의 행만. 기본: 첫 origin='seed' 행의 시각")
    ap.add_argument("--user", help="이 사용자(uid)의 행만")
    args = ap.parse_args(argv)

    if not db.is_available():
        db.init_pool(1, 2)
    if not db.is_available():
        return _refuse("DB 에 연결할 수 없습니다.")
    with db.get_conn() as conn:
        role = db.db_role(conn)
        if role != "dev":
            return _refuse(f"개발 DB 가 아닙니다 (site_settings.db_role={role!r}, 기대값 'dev'). 고치지 않습니다.")
        with conn.cursor() as cur:
            if args.before:
                before = datetime.fromisoformat(args.before)
                if before.tzinfo is None:
                    return _refuse("--before 에 시간대를 붙여 주세요 (예: 2026-11-27T22:00:00+09:00).")
            else:
                cur.execute("SELECT MIN(created_at) FROM trade_log WHERE origin = 'seed'")
                before = cur.fetchone()[0]
                if before is None:
                    return _refuse("origin='seed' 행이 없어 시각 상한을 정할 수 없습니다 — --before 로 주세요.")
            rows = find_targets(cur, before, args.user)
            print(f"시각 상한 {before.isoformat()} · 고칠 행 {len(rows)}개")
            for r in rows:
                print(f"  id={r[0]} user={str(r[1])[:8]}… {r[2]} {r[3]} {r[4]} memo={r[5]!r} at={r[6].isoformat()}")
            if not rows or not args.apply:
                if rows:
                    print("(--apply 를 주면 고친다)")
                return 0
            cur.execute("UPDATE trade_log SET origin = 'seed' WHERE origin = 'user' AND id = ANY(%s)",
                        ([r[0] for r in rows],))
            n = cur.rowcount
        conn.commit()
    print(f"✓ {n}개 행을 origin='seed' 로 고쳤습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
