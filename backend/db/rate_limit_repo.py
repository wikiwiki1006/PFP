"""
db/rate_limit_repo.py
─────────────────────
비로그인 호출자의 **IP 단위** 레이트 리밋.

로그인 사용자의 할당량은 `usage_repo`(계정 단위)가 센다. 비로그인 AI 최적화는
계정이 없으므로 셀 열쇠가 IP 뿐이다. 그 호출 한 번이 Perplexity + Anthropic 을
부르므로, 막지 않으면 비용이 **누구의 것도 아닌 채로** 쌓인다.

프로세스 메모리에 두지 않는다 — Cloud Run 은 인스턴스를 여러 개 띄우고
세션 고정이 없어서, 메모리 카운터는 인스턴스 수만큼 한도가 곱해진다.
`anon_rate_limit` 테이블(schema.py)에 시도 한 건을 한 행으로 남기고, 창 안의
행 수를 센다.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from typing import Optional

from backend.db import DBBusy, get_conn, is_available

logger = logging.getLogger(__name__)

# 한 건이 락을 기다리는 상한. 경쟁은 같은 버킷 안의 비로그인 요청끼리만 일어나고
# 트랜잭션은 COUNT 한 번 + INSERT 한 번이라 실제로는 즉시 잡힌다. 상한을 두는
# 이유는 `usage_repo` 와 같다 — 기다리는 동안 커넥션을 쥐고 있다.
_LOCK_TIMEOUT_MS = 3000

# 정리(purge) 주기와 보존 기간. 창(1시간)보다 훨씬 긴 24시간은 남겨 둔다 —
# 남용이 의심될 때 하루치는 직접 들여다볼 수 있어야 한다.
_PURGE_INTERVAL_SEC = 600
_PURGE_OLDER_THAN_HOURS = 24
_purge_gate = threading.Lock()
_last_purge_at = -math.inf        # monotonic 기준. -inf 라 첫 호출은 반드시 돈다.


def check_and_record(bucket: str, ip: str, per_ip_limit: int, global_limit: int,
                     window_seconds: int) -> tuple[bool, int]:
    """창 안의 시도 수를 세고, 한도 안이면 **같은 트랜잭션에서** 한 건을 기록한다.

    반환은 `(allowed, retry_after_seconds)` 다.

    - `(True, 0)`   — 기록했다. 호출자가 실제로 잡을 시작해도 된다.
    - `(False, n)`  — IP 한도 또는 전체 한도에 걸렸다. `n` 초 뒤에 가장 오래된
                      시도가 창을 벗어나 자리가 난다. 호출자가 429 + Retry-After 를 준다.
    - `DBBusy`      — 락을 제때 못 잡았다. 503 으로 나간다.
    - `RuntimeError` / 그 밖의 예외 — 확인 자체가 불가능하다. **올린다.** 호출자는
                      이걸 통과로 읽으면 안 된다 (§1.3(c): 안전장치는 실패하면 닫는다).

    ## 왜 COUNT 와 INSERT 를 한 트랜잭션에 묶는가

    `usage_repo.consume` 과 같은 이유다. 따로 두면 동시 요청 둘이 모두 2 를 보고
    통과한 뒤 둘 다 기록해 한도 3 에 4 건이 나간다. 슬라이딩 윈도우라 유니크
    제약으로는 못 막으므로 버킷 단위 advisory lock 으로 직렬화한다. `_xact_` 라
    트랜잭션이 어떻게 끝나든 자동으로 풀린다. 락 키에 `anon:` 을 붙이는 것은
    `deep:` · `pfp:` 계열과 체계적으로 겹치지 않게 하기 위해서다.

    락이 IP 가 아니라 **버킷** 단위인 이유는 전체 한도(global_limit) 때문이다 —
    IP 별로 잠그면 서로 다른 IP 둘이 전체 한도의 마지막 한 칸을 같이 지나간다.

    ## 되돌리기가 없다

    429 가 아니라 잡이 나중에 실패해도 이 기록은 남는다. `usage_repo` 와 같은
    판단이다 — 되돌리는 경로를 두면 그중 하나를 빠뜨리는 것이 새 결함이 된다.
    """
    if not bucket or not ip:
        raise ValueError("check_and_record 에 bucket/ip 가 없다")
    if not is_available():
        raise RuntimeError("DB 미연결 — 비로그인 레이트 리밋을 확인할 수 없다")

    key = f"anon:{bucket}"
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = %s", (_LOCK_TIMEOUT_MS,))
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (key,))
                cur.execute(
                    """SELECT COUNT(*) FILTER (WHERE ip = %s), COUNT(*)
                       FROM anon_rate_limit
                       WHERE bucket = %s
                         AND hit_at >= NOW() - (%s * INTERVAL '1 second')""",
                    (ip, bucket, window_seconds),
                )
                ip_hits, all_hits = cur.fetchone()
                ip_hits, all_hits = int(ip_hits), int(all_hits)

                if ip_hits >= per_ip_limit:
                    wait = _seconds_until_slot(cur, bucket, ip, window_seconds,
                                               ip_hits - per_ip_limit)
                    result = (False, wait)
                elif all_hits >= global_limit:
                    wait = _seconds_until_slot(cur, bucket, None, window_seconds,
                                               all_hits - global_limit)
                    result = (False, wait)
                else:
                    cur.execute(
                        "INSERT INTO anon_rate_limit (bucket, ip) VALUES (%s, %s)",
                        (bucket, ip),
                    )
                    result = (True, 0)
    except Exception as e:
        if getattr(e, "pgcode", None) == "55P03":        # lock_not_available
            logger.error(f"비로그인 레이트 리밋 락 대기 초과 (bucket={bucket}, ip={ip}): {e}")
            raise DBBusy(
                "요청이 몰려 지금 처리할 수 없습니다. 잠시 후 다시 시도해 주세요."
            ) from e
        logger.error(f"비로그인 레이트 리밋 확인 실패 (bucket={bucket}, ip={ip}): {e}")
        raise

    # 판정은 끝났다. 정리는 별도 트랜잭션이라 실패해도 판정을 되돌리지 않는다.
    _maybe_purge()
    return result


def check_and_record_windows(bucket: str, ip: str,
                             limits: "list[tuple[int, int, int]]") -> tuple[bool, int]:
    """여러 창(분·시간)을 **한 번에** 세고, 전부 한도 안이면 한 건을 기록한다.

    `limits` 는 `[(window_seconds, per_ip_limit, global_limit), ...]`. 반환은
    `check_and_record` 와 같다 — `(True, 0)` 기록함 / `(False, n)` n 초 뒤 자리.
    확인 자체가 불가능하면 **올린다** (판정은 호출자 몫이다).

    비로그인 **시세** 경로(ISSUES D-3)용이다. `check_and_record` 와 다른 점:

    - 창이 둘 이상이다 (분당 30·시간당 300). 창마다 따로 부르면 트랜잭션이 둘이고
      앞 창만 통과한 시도가 기록으로 남는다. 한 행을 한 번만 쓰고 COUNT 한 번으로 센다.
    - **advisory lock 을 잡지 않는다.** 이 경로는 차트·국면 화면을 여는 모든 비로그인
      요청이 지난다. 버킷 락으로 직렬화하면 그 요청들이 서로를 기다린다. 대가는
      동시에 들어온 요청 수만큼 한도를 넘길 수 있다는 것 — 남용 억제가 목적이라
      (비용 상한이 아니다) 그 정도는 받아들인다. AI 경로(비용)는 계속 락을 쓰는
      `check_and_record` 다.
    """
    if not bucket or not ip or not limits:
        raise ValueError("check_and_record_windows 에 bucket/ip/limits 가 없다")
    if not is_available():
        raise RuntimeError("DB 미연결 — 비로그인 레이트 리밋을 확인할 수 없다")

    widest = max(w for w, _, _ in limits)
    cols, params = [], []
    for w, _, _ in limits:
        cols.append("COUNT(*) FILTER (WHERE ip = %s AND hit_at >= NOW() - (%s * INTERVAL '1 second'))")
        params += [ip, w]
        cols.append("COUNT(*) FILTER (WHERE hit_at >= NOW() - (%s * INTERVAL '1 second'))")
        params += [w]
    params += [bucket, widest]
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""SELECT {', '.join(cols)}
                    FROM anon_rate_limit
                    WHERE bucket = %s
                      AND hit_at >= NOW() - (%s * INTERVAL '1 second')""",
                params,
            )
            counts = [int(v) for v in cur.fetchone()]
            for i, (w, per_ip, glob) in enumerate(limits):
                ip_hits, all_hits = counts[2 * i], counts[2 * i + 1]
                if ip_hits >= per_ip:
                    return False, _seconds_until_slot(cur, bucket, ip, w, ip_hits - per_ip)
                if all_hits >= glob:
                    return False, _seconds_until_slot(cur, bucket, None, w, all_hits - glob)
            cur.execute("INSERT INTO anon_rate_limit (bucket, ip) VALUES (%s, %s)", (bucket, ip))
    _maybe_purge()
    return True, 0


def _seconds_until_slot(cur, bucket: str, ip: Optional[str], window_seconds: int,
                        skip: int) -> int:
    """창 안에서 **자리를 내줄** 시도가 창을 벗어나기까지 남은 초 (최소 1).

    창 안에 `limit` 건이 있으면 가장 오래된 것이 나가는 순간 자리가 난다.
    `limit` 보다 많이 들어 있으면(락이 깨졌던 흔적) 그만큼 더 뒤의 것을 본다 —
    그래서 `skip` 번째(0 기준)로 오래된 행이다. `ip` 가 None 이면 버킷 전체.

    `FLOOR + 1` 이지 `CEIL` 이 아니다. 창은 `hit_at >= NOW() - window` 로
    **경계를 포함**하므로 남은 시간이 정확히 n초일 때 n초 뒤에는 아직 창 안이다.
    CEIL 은 그때 n 을 주고, 그 시각에 다시 온 요청은 또 429 다. FLOOR+1 은
    항상 남은 시간보다 **크게** 주므로 그 시각에는 반드시 자리가 나 있다.
    손해는 최대 1초다. 같은 계산이 `NOW()` 를 두 번 보는데, 트랜잭션 안에서는
    같은 값이라 COUNT 와 어긋나지 않는다.
    """
    where = "bucket = %s AND hit_at >= NOW() - (%s * INTERVAL '1 second')"
    params: list = [window_seconds, bucket, window_seconds]
    if ip is not None:
        where += " AND ip = %s"
        params.append(ip)
    params.append(max(0, skip))
    cur.execute(
        f"""SELECT FLOOR(EXTRACT(EPOCH FROM
                         (hit_at + (%s * INTERVAL '1 second') - NOW()))) + 1
            FROM anon_rate_limit
            WHERE {where}
            ORDER BY hit_at ASC
            OFFSET %s LIMIT 1""",
        params,
    )
    row = cur.fetchone()
    if not row or row[0] is None:
        # COUNT 가 한도를 넘겼는데 행이 안 잡히는 일은 없어야 한다. 그래도 그
        # 경우 0 을 주면 화면이 즉시 재시도를 권하고 다시 429 를 받는다 — 창
        # 길이를 준다. 안내가 보수적일 뿐 막을 것을 못 막지는 않는다.
        logger.warning(f"레이트 리밋 재시도 시각을 못 구했다 (bucket={bucket}, ip={ip})")
        return int(window_seconds)
    return max(1, int(row[0]))


def _maybe_purge() -> None:
    """요청이 들어오는 김에 하는 정리. 프로세스당 10분에 한 번만 실제로 돈다.

    창은 1시간이라 그보다 오래된 행은 판정에 쓰이지 않는다 — 지우지 않아도
    틀리지는 않지만 테이블이 끝없이 자란다. 이것만으로는 **비로그인 요청이 끊기면
    정리도 멈춰** 처리방침의 '24시간 보관' 을 넘긴다. 그래서 수집기 주기
    (db/scheduler._update_daily_prices → `purge_expired`)도 같은 정리를 부른다.

    실패해도 올리지 않는다 — 정리 실패가 방금 끝난 판정을 503 으로 바꾸면 안
    된다. 대신 로그에 남는다 (§1.3: `except: pass` 가 아니다).
    """
    global _last_purge_at
    now = time.monotonic()
    with _purge_gate:
        if now - _last_purge_at < _PURGE_INTERVAL_SEC:
            return
        _last_purge_at = now
    purge_expired()


def purge_expired(older_than_hours: int = _PURGE_OLDER_THAN_HOURS) -> Optional[int]:
    """보관 기간(24시간)이 지난 IP 기록을 지운다. 지운 행 수, 실패면 None (경고 로그).

    IP 주소는 개인정보다 — 처리방침이 '24시간' 이라고 적는다. 수집기(Cloud Scheduler 20분 주기)가
    매번 부르므로 비로그인 트래픽이 없어도 최대 24시간 + 한 주기 안에 지워진다.
    """
    if not is_available():
        logger.warning("anon_rate_limit 정리 건너뜀: DB 미연결 (다음 주기에 다시 시도)")
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM anon_rate_limit "
                    "WHERE hit_at < NOW() - (%s * INTERVAL '1 hour')",
                    (older_than_hours,),
                )
                n = cur.rowcount
        if n:
            logger.info(f"anon_rate_limit 정리: {n}행 삭제")
        return n
    except Exception as e:
        logger.warning(f"anon_rate_limit 정리 실패 (다음 주기에 다시 시도): {e}")
        return None
