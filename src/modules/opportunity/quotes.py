"""盘中报价：只取最新价，用于触发判定。

批量走腾讯快照（与集合竞价同一数据源），60 只一批；取不到的票直接跳过，
由上层把「没有报价」与「没触发」区分开，不猜价格。
"""

from __future__ import annotations

import logging

import httpx

logger = logging.getLogger(__name__)

BATCH = 60


def fetch(symbols: list[str], *, timeout: float = 10.0) -> dict[str, dict]:
    from src.modules.screener.auction import _parse, _quote_key

    out: dict[str, dict] = {}
    unique = [str(symbol) for symbol in dict.fromkeys(symbols) if symbol]
    for start in range(0, len(unique), BATCH):
        chunk = unique[start : start + BATCH]
        url = "https://qt.gtimg.cn/q=" + ",".join(_quote_key(symbol) for symbol in chunk)
        try:
            response = httpx.get(url, timeout=timeout)
            response.encoding = "gbk"
            for line in response.text.splitlines():
                if "=" not in line:
                    continue
                row = _parse(line)
                if not row or not row.get("last"):
                    continue
                out[str(row["symbol"])] = {
                    "last": float(row["last"]),
                    "quote_time": row.get("quote_time") or "",
                }
        except Exception:  # noqa: BLE001
            logger.warning("[机会中心] 盘中报价抓取失败 offset=%s", start)
    return out
