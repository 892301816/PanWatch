"""通达信 mootdx vendor：A 股分钟 K 线（量/额）与实时快照行情。

背景：mootdx 0.11.7 / tdxpy 0.2.7 使用旧版通达信 TCP 协议；2026-09-10 起
通达信公共行情服务器拒绝旧协议的行情命令（bars / quotes 返回空壳或
``struct.error: unpack requires a buffer of 4 bytes``）。本 provider 保留
``mootdx`` 名称、配置和优先级，底层改用 tdxdata 0.2.15（2026-09 新协议，
纯 Python、无额外依赖）。

- K 线只处理 A 股分钟周期（m1/m5/m15/m30/m60）；日/周/月、非 A 股、北交所
  返回空，保证日 K 路由仍由现有日线数据源负责。
- 实时行情只补齐核心量价字段（现价/开高低/昨收/量额），PE、换手率、量比等
  为 None；原始接口的五档盘口暂不进 Quote 模型。
- 旧协议 mootdx 为可选依赖：未安装 tdxdata 时给出明确错误，由 Engine 自动
  继续尝试下一数据源。
- 连接按进程复用；失败时切到下一个公共节点并进入短暂冷却，避免节点不可用时
  每次请求都拖慢主源回退。失败原因分为超时 / 连接失败 / 解析错误 / 空数据。
- tdxdata 的响应读取默认会在首个数据包后阻塞到 socket 超时（约 4 秒）；
  本适配器覆写读取循环，按首包+短暂空闲判定结束，正常请求约 0.1~0.2 秒。
"""

from __future__ import annotations

import logging
import math
import socket
import struct
import threading
import time
import zlib
from datetime import datetime
from typing import Any, Callable

from marketdata.symbol import Market, Symbol
from marketdata.types import Bar, Quote
from marketdata.vendors.base import KlineVendor, QuoteVendor

logger = logging.getLogger(__name__)

# tdxdata category: 0=5m 1=15m 2=30m 3=60m 8=1m（9=日线，本 vendor 不使用）
_PERIOD_CATEGORY: dict[str, int] = {
    "m1": 8,
    "m5": 0,
    "m15": 1,
    "m30": 2,
    "m60": 3,
}

_MAX_BARS = 800
# tdxdata 的批量报价响应解析目前只识别 1 / 2 / 5 只；按 2 只一批最稳。
_MAX_QUOTE_BATCH = 2
_DEFAULT_HOST = "101.35.121.35"
_DEFAULT_PORT = 7709
_DEFAULT_TIMEOUT = 3.0
_DEFAULT_COOLDOWN = 30.0
_DEFAULT_MAX_SERVERS = 2
_IDLE_GRACE_SEC = 0.2
_CONNECT_SETTLE_SEC = 0.35

_REASON_LABELS: dict[str, str] = {
    "timeout": "超时",
    "parse": "解析错误",
    "empty": "空数据",
    "connect": "连接失败",
    "cooldown": "冷却中",
}

_MISSING_DEPENDENCY_MSG = (
    "通达信 mootdx 数据源依赖 tdxdata 未安装或不可用；请先安装可选依赖 "
    "requirements-mootdx.txt（python -m pip install --no-deps -r requirements-mootdx.txt）"
)

_lock = threading.RLock()
_client: Any | None = None
_client_key: tuple[tuple[tuple[str, int], ...], float] | None = None
_client_server: tuple[str, int] | None = None
_fail_until = 0.0
_server_cursor = 0
_last_failure: "MootdxError | None" = None


class MootdxError(RuntimeError):
    """带失败分类的 mootdx 取数错误（timeout / parse / empty / connect / cooldown）。"""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        label = _REASON_LABELS.get(reason, "失败")
        super().__init__(f"{label}：{detail}" if detail else label)


def last_failure() -> "MootdxError | None":
    """最近一次失败（用于数据源测试面板展示真实原因；成功时清空）。"""
    with _lock:
        return _last_failure


def missing_dependency_error() -> str:
    """返回 tdxdata 不可用的原因；可用时返回空字符串。供数据源页测试提示用。"""
    try:
        from tdxdata import TdxClient  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        return f"{_MISSING_DEPENDENCY_MSG}（{type(exc).__name__}: {exc}）"
    return ""


def reset_client() -> None:
    """关闭并清空连接、节点游标、冷却与最近错误（测试/重载时使用）。"""
    global _fail_until, _server_cursor, _last_failure
    with _lock:
        _drop_client_locked()
        _fail_until = 0.0
        _server_cursor = 0
        _last_failure = None


def _drop_client_locked() -> None:
    global _client, _client_key, _client_server
    if _client is not None:
        try:
            _client.close()
        except Exception:  # noqa: BLE001
            pass
    _client = None
    _client_key = None
    _client_server = None


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _records(payload: Any) -> list[dict]:
    """把 tdxdata 返回的 list / DataFrame / dict 统一成行字典列表。"""
    if payload is None:
        return []
    if isinstance(payload, dict):
        return [payload]
    if hasattr(payload, "to_dict"):
        try:
            rows = payload.to_dict("records")
        except Exception:  # noqa: BLE001
            rows = []
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    if isinstance(payload, (list, tuple)):
        return [row for row in payload if isinstance(row, dict)]
    return []


def _is_nonempty(payload: Any) -> bool:
    if payload is None:
        return False
    empty = getattr(payload, "empty", None)
    if isinstance(empty, bool):
        return not empty
    if isinstance(payload, (list, tuple, dict)):
        return len(payload) > 0
    return True


def _int_config(config: dict, key: str, default: int) -> int:
    try:
        return int(config.get(key, default))
    except (TypeError, ValueError):
        return default


def _float_config(config: dict, key: str, default: float) -> float:
    try:
        value = float(config.get(key, default))
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) and value > 0 else default


def _parse_server_item(item: Any) -> tuple[str, int] | None:
    if isinstance(item, str):
        text = item.strip()
        if not text:
            return None
        # 支持 "ip:port" / "ip,port"；不带端口时按通达信默认 7709
        sep = ":" if ":" in text else "," if "," in text else ""
        if sep:
            host, _, port_text = text.rpartition(sep)
            try:
                port = int(port_text.strip())
            except ValueError:
                return None
            host = host.strip()
        else:
            host, port = text, _DEFAULT_PORT
        return (host, port) if host and 0 < port < 65536 else None
    if isinstance(item, (list, tuple)) and len(item) >= 2:
        # 兼容旧的 (站点名, ip, port) 与新的 (ip, port) 配置
        host_value, port_value = (item[1], item[2]) if len(item) >= 3 else (item[0], item[1])
        host = str(host_value).strip()
        try:
            port = int(port_value)
        except (TypeError, ValueError):
            return None
        return (host, port) if host and 0 < port < 65536 else None
    if isinstance(item, dict):
        return _parse_server_item([item.get("host") or item.get("ip") or item.get("addr"), item.get("port")])
    return None


def _servers(config: dict) -> list[tuple[str, int]]:
    """读取用户配置的节点；留空时用 tdxdata 新协议节点列表（默认节点排第一）。"""
    raw = config.get("server")
    configured: list[tuple[str, int]] = []
    if isinstance(raw, str):
        configured = [s for part in raw.split(",") if (s := _parse_server_item(part))]
    elif isinstance(raw, (list, tuple)):
        if len(raw) >= 2 and isinstance(raw[0], str) and str(raw[0]).replace(".", "").isdigit():
            one = _parse_server_item(raw)
            configured = [one] if one else []
        else:
            configured = [s for item in raw if (s := _parse_server_item(item))]
    elif raw:
        one = _parse_server_item(raw)
        configured = [one] if one else []
    if configured:
        return configured

    default = (_DEFAULT_HOST, _DEFAULT_PORT)
    try:
        from tdxdata.client import DEFAULT_HOST, PORT

        default = (str(DEFAULT_HOST), int(PORT))
    except Exception:  # noqa: BLE001
        pass
    out: list[tuple[str, int]] = [default]
    try:
        from tdxdata.pool2 import load_servers

        for item in load_servers():
            parsed = _parse_server_item(item)
            if parsed and parsed not in out:
                out.append(parsed)
    except Exception:  # noqa: BLE001
        pass
    return out


def _describe_exception(exc: BaseException, *, server: tuple[str, int] | None = None) -> tuple[str, str]:
    """把底层异常分类为超时 / 解析错误 / 连接失败，保留原始错误摘要。"""
    text = (str(exc) or type(exc).__name__).strip()
    lowered = text.lower()
    where = f"节点 {server[0]}:{server[1]} " if server else ""
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in lowered or "timeout" in lowered:
        return "timeout", f"{where}请求超时（{type(exc).__name__}: {text}）"
    if isinstance(exc, (ConnectionError, OSError)):
        return "connect", f"{where}连接异常（{type(exc).__name__}: {text}）"
    if isinstance(exc, (struct.error, zlib.error, IndexError, KeyError, ValueError, TypeError, UnicodeDecodeError)):
        return "parse", f"{where}返回数据解析失败（{type(exc).__name__}: {text}）"
    return "parse", f"{where}处理响应失败（{type(exc).__name__}: {text}）"


def _new_client(host: str, port: int, timeout: float) -> Any:
    """创建并连接 tdxdata 新协议客户端。

    tdxdata 0.2.15 的 ``_recv`` 在收到首包后仍会把 socket 阻塞到 4 秒超时，
    导致每个请求固定 ~4 秒。这里只覆写读取循环（协议/解析仍全部复用 tdxdata），
    首包后按 0.2 秒空闲/TCP 分段收尾；800 根分钟 K 与批量报价均已实测。
    """
    try:
        from tdxdata import TdxClient
        from tdxdata.client import C02
        from tdxdata.commands.auth import build_auth
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"{_MISSING_DEPENDENCY_MSG}（{type(exc).__name__}: {exc}）") from exc

    class _FastTdxClient(TdxClient):
        def __init__(self, host: str, port: int, timeout: float):
            super().__init__(host, port)
            self._request_timeout = timeout

        def connect(self):
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(self._request_timeout)
            self.sock.connect((self.host, self.port))
            self._send_wait(C02)
            self._send_wait(build_auth())

        def _recv(self, secs: float = 3.0) -> bytes:
            buf = bytearray()
            deadline = time.monotonic() + max(0.05, float(secs))
            got_data = False
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                wait = min(remaining, _IDLE_GRACE_SEC) if got_data else remaining
                self.sock.settimeout(max(0.01, wait))
                try:
                    chunk = self.sock.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                if not got_data:
                    got_data = True
                    deadline = min(deadline, time.monotonic() + _CONNECT_SETTLE_SEC)
            return bytes(buf)

    client = _FastTdxClient(host, port, timeout)
    try:
        client.connect()
    except Exception:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass
        raise
    return client


def _connect_next_locked(servers: list[tuple[str, int]], timeout: float) -> Any:
    global _client, _client_key, _client_server, _server_cursor
    _drop_client_locked()
    server = servers[_server_cursor % len(servers)]
    _server_cursor = (_server_cursor + 1) % len(servers)
    try:
        client = _new_client(server[0], server[1], timeout)
    except Exception as exc:  # noqa: BLE001
        if "requirements-mootdx.txt" in str(exc):
            raise
        reason, detail = _describe_exception(exc, server=server)
        raise MootdxError(reason, detail) from exc
    _client = client
    _client_key = (tuple(servers), timeout)
    _client_server = server
    return client


def _ensure_client_locked(servers: list[tuple[str, int]], timeout: float) -> Any:
    key = (tuple(servers), timeout)
    if _client is not None and _client_key == key:
        return _client
    return _connect_next_locked(servers, timeout)


def _call(config: dict, action: Callable[[Any], Any]) -> Any | None:
    """线程安全执行 tdxdata 调用；失败/空结果自动切换节点，全部失败进入冷却。

    - 节点不可达/超时 → MootdxError("timeout"/"connect", ...)
    - 节点返回损坏/不完整数据 → MootdxError("parse", ...)
    - 节点正常返回但没有数据 → MootdxError("empty", ...)
    - 冷却期 → 返回 None（上层按空结果处理，让 Engine 立即回退，避免拖慢请求）。
    """
    global _fail_until, _last_failure
    servers = _servers(config)
    if not servers:
        err = MootdxError("connect", "没有可用的通达信公共节点（请检查 config.server）")
        with _lock:
            _last_failure = err
        raise err
    timeout = _float_config(config, "timeout", _DEFAULT_TIMEOUT)
    cooldown = _float_config(config, "cooldown", _DEFAULT_COOLDOWN)
    attempts = max(1, min(_int_config(config, "max_servers", _DEFAULT_MAX_SERVERS), len(servers)))
    with _lock:
        if _fail_until > time.monotonic():
            return None
        failures: list[MootdxError] = []
        for _ in range(attempts):
            server: tuple[str, int] | None = None
            try:
                client = _ensure_client_locked(servers, timeout)
                server = _client_server
                payload = action(client)
            except MootdxError as exc:
                failures.append(exc)
                _drop_client_locked()
                continue
            except Exception as exc:  # noqa: BLE001
                if "requirements-mootdx.txt" in str(exc):
                    _drop_client_locked()
                    raise
                server = _client_server or server
                reason, detail = _describe_exception(exc, server=server)
                failures.append(MootdxError(reason, detail))
                _drop_client_locked()
                continue
            if _is_nonempty(payload):
                _fail_until = 0.0
                _last_failure = None
                return payload
            server = _client_server or server or ("?", _DEFAULT_PORT)
            failures.append(MootdxError("empty", f"节点 {server[0]}:{server[1]} 返回 0 条"))
            _drop_client_locked()
        _fail_until = time.monotonic() + cooldown
        if failures:
            if len(failures) == 1:
                err = failures[0]
            else:
                err = MootdxError(
                    failures[-1].reason,
                    "；".join(str(item) for item in failures[:4]),
                )
            _last_failure = err
            raise err
        return None


def _minute_time(value: Any) -> str:
    """把 tdxdata 的 datetime/Timestamp 归一化为 YYYY-MM-DD HH:MM。"""
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        try:
            return value.strftime("%Y-%m-%d %H:%M")
        except Exception:  # noqa: BLE001
            pass
    text = str(value).strip()
    if not text:
        return ""
    normalized = text.replace("T", " ").replace("/", "-")
    for candidate in (normalized[:19], normalized[:16]):
        try:
            return datetime.fromisoformat(candidate).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    for fmt in ("%Y%m%d%H%M%S", "%Y%m%d%H%M"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    return text


def _parse_minute_bars(payload: Any, count: int) -> list[Bar]:
    """解析 tdxdata bars() 的分钟 K。

    tdxdata 新协议里分钟 K 的 ``vol`` 为**股**（日线和盘口报价的 ``vol`` 为手），
    PanWatch 的 Bar.volume 全链路统一为手，因此分钟 K 需 /100；amount 为元。
    """
    by_time: dict[str, Bar] = {}
    for row in _records(payload):
        date = _minute_time(row.get("datetime") or row.get("date"))
        if not date:
            continue
        open_ = _num(row.get("open"))
        close = _num(row.get("close"))
        high = _num(row.get("high"))
        low = _num(row.get("low"))
        if None in (open_, close, high, low) or close <= 0:
            continue
        volume = _num(row.get("vol"))
        if volume is None:
            volume = _num(row.get("volume"))
        amount = _num(row.get("amount"))
        by_time[date] = Bar(
            date=date,
            open=open_,
            close=close,
            high=high,
            low=low,
            volume=(volume / 100.0) if volume is not None else 0.0,
            amount=amount,
        )
    bars = sorted(by_time.values(), key=lambda bar: bar.date)
    return bars[-count:] if len(bars) > count else bars


def _parse_quotes(payload: Any) -> list[Quote]:
    """解析 tdxdata quotes() 的 A 股快照。vol 为手、amount 为元。"""
    out: list[Quote] = []
    for row in _records(payload):
        code = str(row.get("code") or "").strip()
        price = _num(row.get("price"))
        if not code or price is None or price <= 0:
            continue
        prev_close = _num(row.get("last_close"))
        if prev_close is not None and prev_close <= 0:
            prev_close = None
        change_amount = price - prev_close if prev_close is not None else None
        change_pct = (change_amount / prev_close * 100.0) if prev_close else None
        out.append(
            Quote(
                symbol=code,
                market=Market.CN.value,
                current_price=price,
                prev_close=prev_close,
                open_price=_num(row.get("open")),
                high_price=_num(row.get("high")),
                low_price=_num(row.get("low")),
                change_amount=change_amount,
                change_pct=change_pct,
                volume=_num(row.get("vol")),
                turnover=_num(row.get("amount")),
            )
        )
    return out


def _quote_market(code: str) -> int:
    """tdxdata/通达信市场编号：0=深市，1=沪市（5/6/9 开头为沪市）。"""
    return 1 if code.startswith(("5", "6", "9")) else 0


def _unsupported_bj(code: str) -> bool:
    # tdxdata 不支持北交所（4/8/92 开头）；跳过，让上层按缺失标的回退其他源。
    return code.startswith(("4", "8", "920"))


class MootdxKlineVendor(KlineVendor):
    """A 股分钟 K 线：1/5/15/30/60 分钟，含成交量与成交额。日线周期返回空。"""

    name = "mootdx"
    supports_markets = {"CN"}

    def fetch(self, symbols: list[Symbol], config: dict) -> list[Bar]:
        if not symbols:
            return []
        cfg = config or {}
        period = str(cfg.get("period") or "day").strip().lower()
        category = _PERIOD_CATEGORY.get(period)
        if category is None:
            return []
        sym = symbols[0]
        if sym.market != Market.CN or not sym.code or _unsupported_bj(sym.code):
            return []
        count = max(1, min(_int_config(cfg, "days", 60), _MAX_BARS))
        market = _quote_market(sym.code)
        payload = _call(cfg, lambda client: client.bars(category, sym.code, 0, count, market=market))
        if payload is None:
            return []
        bars = _parse_minute_bars(payload, count)
        if not bars:
            raise MootdxError("parse", f"节点返回 {len(_records(payload))} 行数据，但无法解析出有效分钟 K 线")
        return bars


class MootdxQuoteVendor(QuoteVendor):
    """A 股实时快照：现价、开高低、昨收、累计成交量/额（可选补充量能）。"""

    name = "mootdx"
    supports_markets = {"CN"}

    def fetch(self, symbols: list[Symbol], config: dict) -> list[Quote]:
        syms: list[Symbol] = []
        seen: set[str] = set()
        for sym in symbols or []:
            if sym.market != Market.CN or not sym.code or _unsupported_bj(sym.code) or sym.code in seen:
                continue
            seen.add(sym.code)
            syms.append(sym)
        if not syms:
            return []
        cfg = config or {}
        by_symbol: dict[str, Quote] = {}
        for start in range(0, len(syms), _MAX_QUOTE_BATCH):
            chunk = syms[start : start + _MAX_QUOTE_BATCH]
            items = [(_quote_market(sym.code), sym.code) for sym in chunk]
            payload = _call(cfg, lambda client, items=items: client.quotes(items))
            if payload is None:
                return []
            quotes = _parse_quotes(payload)
            if payload and not quotes:
                raise MootdxError("parse", f"节点返回 {len(_records(payload))} 条报价，但无法解析出有效字段")
            for quote in quotes:
                by_symbol.setdefault(quote.symbol, quote)
        return [by_symbol[sym.code] for sym in syms if sym.code in by_symbol]
