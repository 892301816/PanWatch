"""截图导入：用视觉模型把同花顺/券商截图识别成可复核的持仓或成交。

两种模式：

- ``positions``：持仓截图 → 持仓差异预览，可生成估算流水、同步资金和 Agent 绑定；
- ``trades``：成交/交割单截图 → 交易流水，复用 ``trade_ingest`` 的费率与幂等逻辑。

识别结果先返回预览（含与当前持仓的差异），由用户确认后再提交；提交不再调用模型。
图片会发送给用户自己配置的 AI 服务（DeepSeek/opencode 等），不会外传其它数据。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import os
import re
import tempfile
from datetime import date as date_cls
from typing import Any

from sqlalchemy.orm import Session

from src.modules.portfolio import trade_ingest
from src.platform.persistence.models import Account, Position, Stock

logger = logging.getLogger(__name__)

MODES = {"positions", "trades"}
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_SIDE = 1600
AI_TIMEOUT_SEC = 120

SYSTEM_PROMPT = (
    "你是券商/同花顺截图结构化助手。只输出 JSON，不要解释、不要 markdown 代码块。"
    "先判断截图实际类型：positions=持仓/我的持仓；trades=当日成交/历史成交/成交查询/交割单；"
    "other=其他（含当日委托、历史委托、撤单、资产概览等）。"
    "截图实际类型与用户所选模式不一致时，rows 返回空数组，hint 简短说明实际页面类型，不要硬套字段。"
    "看不清的字段填 null；不要编造不存在的行；忽略合计、汇总、表头行。"
)

POSITION_PROMPT = (
    "用户选择了『持仓截图』模式，但请先判断截图实际类型。"
    "screenshot_type 只能是 positions（我的持仓/持仓页）、trades（当日成交/历史成交/成交查询/交割单）"
    "或 other（其他，含当日委托/历史委托）。"
    "若 screenshot_type 是 trades 或 other：输出 "
    '{"screenshot_type":"trades 或 other","rows":[],"summary":{},"hint":"这是…页面，不能按持仓提取"}，'
    "不要从成交页或委托页强行提取持仓行。"
    "仅当 screenshot_type=positions 时，按以下结构提取："
    '{"screenshot_type":"positions","rows":[{"symbol":"6位代码（截图没有就 null）","name":"名称",'
    '"quantity":持仓数量,"available":可用数量,"cost_price":成本价,"last_price":现价,"market_value":市值}],'
    '"summary":{"broker":"券商名称","total_assets":总资产,"market_value":总市值,'
    '"available":可用资金,"withdrawable":可取资金,"floating_pnl":浮动盈亏,'
    '"daily_pnl":当日参考盈亏,"daily_pnl_pct":当日盈亏百分比,"position_ratio":仓位百分比},'
    '"hint":""}。'
    "要求："
    "1) 持仓数量是『持仓』不是『可用』；数量为 0 的清仓股也要保留一行（quantity=0），不要漏；"
    "2) 金额和数字不要带千分位、货币符号和百分号；看不清的字段填 null；"
    "3) 只提取当前账户，忽略已清仓列表、合计行和表头。"
)

TRADE_PROMPT = (
    "用户选择了『成交截图』模式，但请先判断截图实际类型。"
    "screenshot_type 只能是 trades（当日成交/历史成交/成交查询/交割单）、positions（我的持仓/持仓页）"
    "或 other（其他）；当日委托/历史委托/未成交订单属于 other，绝不能当成成交导入。"
    "若截图实际不是成交页：输出 "
    '{"screenshot_type":"positions 或 other","rows":[],"broker":"券商名称（有则填）","hint":"这是…页面，不能按成交提取"}。'
    "仅当 screenshot_type=trades 时，按以下结构逐行提取每笔成交："
    '{"screenshot_type":"trades","broker":"券商名称（顶部或摘要可见时填，否则 null）",'
    '"rows":[{"trade_date":"YYYY-MM-DD或null","time":"HH:MM:SS或null","action":"buy 或 sell",'
    '"symbol":"6位代码，截图没有就 null，不要猜","name":"名称","quantity":数量,"price":成交价,"amount":成交金额,'
    '"commission":佣金,"stamp_duty":印花税,"transfer_fee":过户费,"external_id":"成交编号或 null"}],"hint":""}。'
    "要求："
    "1) 每行一笔，保留页面上的每笔买入和卖出，不要合并；action 只能是 buy/sell。"
    "2) 『当日成交』页常常只有股票名称、成交时间、成交价、成交量、成交额和『买入/卖出』方向，没有 6 位代码、日期和费用："
    "这种截图仍属于 trades；name 必须提取，symbol 不要凭记忆猜（缺失填 null），日期缺失填 null，费用缺失填 null，"
    "系统会把空日期按当天处理并按股票名称匹配代码。"
    "3) 若同一列显示成『卖出 2130.000』或『买入 2040.000』，前面的『卖出/买入』是方向，后面的数值是成交额；"
    "不要把方向看成负数，也不要漏行。"
    "4) 数字不要带千分位、货币符号和百分号；忽略表头、汇总、合计行；"
    "5) 截图顶部如有券商名称或账号信息也一并提取到 broker；看不清的字段填 null。"
)


class ScreenshotError(ValueError):
    """可展示给用户的识别错误。"""


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        text = str(value).replace(",", "").replace("，", "").replace("%", "").strip()
        text = re.sub(r"[^\d.\-]", "", text)
        number = float(text)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    number = _to_float(value)
    return int(round(number)) if number is not None else None


def _normalize_symbol(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return ""
    return digits.zfill(6) if len(digits) <= 6 else digits[-6:]


def _normalize_date(value: Any, today: date_cls | None = None) -> str:
    today = today or date_cls.today()
    text = str(value or "").strip()
    match = re.search(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})", text)
    if match:
        return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
    return today.isoformat()


def _normalize_time(value: Any) -> str:
    match = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", str(value or ""))
    if not match:
        return ""
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return ""
    return f"{hour:02d}:{minute:02d}:{int(match.group(3) or 0):02d}"


def _normalize_action(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    if text in ("buy", "b", "买入", "买"):
        return "buy"
    if text in ("sell", "s", "卖出", "卖"):
        return "sell"
    if "买入" in text or "buy" in text:
        return "buy"
    if "卖出" in text or "sell" in text:
        return "sell"
    return None


def _value(raw: dict, *keys: str) -> Any:
    for key in keys:
        value = raw.get(key)
        if value not in (None, ""):
            return value
    return None


def _canonical_screen_type(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text in {"positions", "position", "holdings", "holding", "持仓", "持仓截图", "我的持仓"}:
        return "positions"
    if text in {
        "trades", "trade", "transactions", "deals", "成交", "成交截图",
        "当日成交", "历史成交", "成交查询", "交割单", "成交明细",
    }:
        return "trades"
    if text in {"other", "unknown", "其他"}:
        return "other"
    return None


def _detect_screenshot_mode(payload: dict, requested_mode: str) -> str | None:
    """判断视觉模型给出的截图类型，决定是否需要切换到另一套提示词重试。"""
    declared = _canonical_screen_type(
        _value(payload, "screenshot_type", "image_type", "screen_type", "type")
    )
    if declared in {"positions", "trades"}:
        return declared if declared != requested_mode else None
    # 兼容未返回 screenshot_type 的模型：仅在当前模式没有识别到行时用 hint 判断。
    rows = payload.get("rows")
    if isinstance(rows, list) and rows:
        return None
    hint = str(payload.get("hint") or "")
    if requested_mode == "positions":
        if (
            any(word in hint for word in ("当日成交", "历史成交", "成交查询", "成交明细", "交割单"))
            and any(word in hint for word in ("不是", "并非", "没有持仓", "非持仓", "不能按持仓", "没有可提取"))
        ):
            return "trades"
    elif requested_mode == "trades":
        if (
            any(word in hint for word in ("我的持仓", "持仓页", "持仓截图"))
            and any(word in hint for word in ("不是", "并非", "没有成交", "非成交", "不能按成交", "没有可提取"))
        ):
            return "positions"
    return None


def _extract_broker(payload: dict) -> str:
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    broker = str(summary.get("broker") or payload.get("broker") or "").strip()
    return broker


def parse_model_json(text: str) -> dict:
    """从模型回复里抠出 JSON；兼容 ```json 包裹、前后废话、裸数组。"""
    raw = (text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {"rows": value}
    except (TypeError, ValueError):
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        try:
            value = json.loads(raw[start:end + 1])
            return value if isinstance(value, dict) else {"rows": value}
        except (TypeError, ValueError):
            pass
    start, end = raw.find("["), raw.rfind("]")
    if start >= 0 and end > start:
        try:
            return {"rows": json.loads(raw[start:end + 1])}
        except (TypeError, ValueError):
            pass
    return {}


def normalize_holdings(raw_rows: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for raw in raw_rows or []:
        if not isinstance(raw, dict):
            continue
        symbol = _normalize_symbol(raw.get("symbol") or raw.get("code"))
        name = str(raw.get("name") or "").strip()
        # 注意：数量 0 是合法的清仓行，不能用 `or` 兜底（0 会被当成假值）
        quantity_value = raw.get("quantity")
        if quantity_value is None:
            quantity_value = raw.get("hold_quantity")
        quantity = _to_int(quantity_value)
        if quantity is None or quantity < 0:
            continue
        if not symbol and not name:
            continue
        cost_value = raw.get("cost_price")
        if cost_value is None:
            cost_value = raw.get("cost")
        cost = _to_float(cost_value) or 0.0
        last_value = raw.get("last_price")
        if last_value is None:
            last_value = raw.get("price")
        last = _to_float(last_value)
        available_value = raw.get("available")
        if available_value is None:
            available_value = raw.get("available_quantity")
        if cost <= 0 and last:
            cost = last
        if quantity > 0 and cost <= 0:
            continue
        rows.append(
            {
                "symbol": symbol,
                "name": name,
                "quantity": quantity,
                "available": _to_int(available_value),
                "cost_price": round(cost, 4),
                "last_price": round(last, 4) if last else None,
                "market_value": _to_float(raw.get("market_value")),
                "closing": quantity == 0,
                "status": "",
                "message": "",
                "current_quantity": None,
                "current_cost": None,
            }
        )
    return rows


def normalize_summary(raw: Any) -> dict:
    summary = raw if isinstance(raw, dict) else {}
    return {
        "broker": str(summary.get("broker") or "").strip(),
        "total_assets": _to_float(summary.get("total_assets")),
        "market_value": _to_float(summary.get("market_value")),
        "available": _to_float(summary.get("available")),
        "withdrawable": _to_float(summary.get("withdrawable")),
        "floating_pnl": _to_float(summary.get("floating_pnl")),
        "daily_pnl": _to_float(summary.get("daily_pnl")),
        "daily_pnl_pct": _to_float(summary.get("daily_pnl_pct")),
        "position_ratio": _to_float(summary.get("position_ratio")),
    }


def _broker_warning(broker: str, account: Account) -> str:
    if not broker or not account.name:
        return ""
    left, right = broker.strip(), account.name.strip()
    if left == right or left in right or right in left:
        return ""
    # 只在两边都像券商名时提示，避免自定义账户名误报
    if "证券" in left and "证券" in right:
        return f"截图券商是「{left}」，当前记账账户是「{right}」，请确认没有记错账户"
    return ""


def normalize_trades(raw_rows: list[dict], today: date_cls | None = None) -> list[dict]:
    rows: list[dict] = []
    for raw in raw_rows or []:
        if not isinstance(raw, dict):
            continue
        symbol = _normalize_symbol(raw.get("symbol") or raw.get("code"))
        name = str(_value(raw, "name", "stock_name", "security_name") or "").strip()
        action = _normalize_action(_value(raw, "action", "direction", "side"))
        quantity = _to_int(_value(raw, "quantity", "qty", "volume", "deal_quantity"))
        price = _to_float(_value(raw, "price", "deal_price", "trade_price", "avg_price"))
        reason = ""
        if not action:
            reason = "未识别买卖方向"
        elif not symbol and not name:
            reason = "缺少证券代码和名称"
        elif not quantity or quantity <= 0:
            reason = "缺少成交数量"
        elif not price or price <= 0:
            reason = "缺少成交价格"
        fees = {
            "commission": abs(_to_float(raw.get("commission")) or 0.0),
            "stamp_duty": abs(_to_float(raw.get("stamp_duty")) or 0.0),
            "transfer_fee": abs(_to_float(raw.get("transfer_fee")) or 0.0),
            "other_fee": 0.0,
        }
        fees["total"] = round(sum(fees.values()), 2)
        amount = _to_float(_value(raw, "amount", "turnover", "deal_amount"))
        if amount is None and price and quantity:
            amount = round(price * quantity, 2)
        rows.append(
            {
                "line": len(rows) + 1,
                "ok": not reason,
                "reason": reason,
                "status": "" if not reason else "invalid",
                "action": action,
                "symbol": symbol,
                "name": name,
                "quantity": quantity or 0,
                "price": round(price or 0.0, 4),
                "amount": amount,
                "trade_date": _normalize_date(_value(raw, "trade_date", "date", "deal_date"), today),
                "time": _normalize_time(_value(raw, "time", "trade_time", "deal_time")),
                "external_id": str(_value(raw, "external_id", "deal_id", "trade_id", "contract_no") or "").strip(),
                "fees": fees,
                "warnings": [],
            }
        )
    return rows


def _prepare_image(image_bytes: bytes) -> str:
    """把截图转成 PNG 并限制最长边，减小体积与模型 token。"""
    try:
        from PIL import Image

        image = Image.open(io.BytesIO(image_bytes))
        image = image.convert("RGB")
        width, height = image.size
        if max(width, height) > MAX_SIDE:
            image.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
        handle, path = tempfile.mkstemp(suffix=".png")
        os.close(handle)
        image.save(path, "PNG", optimize=True)
        return path
    except Exception as exc:  # noqa: BLE001 — 没有 PIL 就原样保存
        logger.debug("截图预处理失败，按原图上传: %s", exc)
        handle, path = tempfile.mkstemp(suffix=".png")
        with os.fdopen(handle, "wb") as file:
            file.write(image_bytes)
        return path


async def _recognize(image_bytes: bytes, mode: str, db: Session, model_id: int | None) -> dict:
    prompt = POSITION_PROMPT if mode == "positions" else TRADE_PROMPT
    path = _prepare_image(image_bytes)
    try:
        from src.platform.ai.ai_failover import get_configured_failover_client

        client = get_configured_failover_client(db, model_id)
        try:
            content = await asyncio.wait_for(
                client.chat(SYSTEM_PROMPT, prompt, images=[path], temperature=0),
                timeout=AI_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError as exc:
            raise ScreenshotError("图片识别超时，请重试或换一张更清晰的截图") from exc
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            if any(word in message.lower() for word in ("image", "vision", "multimodal", "content")):
                raise ScreenshotError(
                    "当前 AI 模型可能不支持图片，请在设置里换一个视觉模型，或改用文本/交割单导入"
                ) from exc
            raise ScreenshotError(f"图片识别失败：{message[:200]}") from exc
        return {"content": content, **parse_model_json(content)}
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _annotate_positions(db: Session, rows: list[dict], account: Account) -> list[dict]:
    stock_cache: dict[str, Stock | None] = {}

    def finish_preview(row: dict) -> dict:
        """保留用户编辑的估算费用；计算卖出估算盈亏。"""
        raw_fee = row.get("trade_fee")
        try:
            fee = float(raw_fee) if raw_fee not in (None, "") else 0.0
        except (TypeError, ValueError):
            fee = 0.0
        if not math.isfinite(fee) or fee < 0:
            fee = 0.0
        row["trade_fee"] = round(fee, 2)
        row["estimated_pnl"] = None
        if row.get("trade_action") == "sell":
            try:
                price = float(row.get("trade_price"))
                cost = float(row.get("current_cost"))
                qty = int(row.get("trade_quantity") or 0)
            except (TypeError, ValueError):
                return row
            if price > 0 and math.isfinite(cost) and qty > 0:
                row["estimated_pnl"] = round((price - cost) * qty - fee, 2)
        return row

    for row in rows:
        if "trade_fee" not in row or row.get("trade_fee") is None:
            row["trade_fee"] = 0.0
        symbol = str(row.get("symbol") or "")
        name = str(row.get("name") or "")
        cache_key = symbol or f"name:{name}"
        if cache_key not in stock_cache:
            from src.modules.portfolio.screenshot_sync import _stock
            stock_cache[cache_key] = _stock(db, row)
        stock = stock_cache[cache_key]
        if stock is None:
            if symbol and not (row.get("closing") or int(row.get("quantity") or 0) == 0):
                # 有代码但不在自选：提交时自动创建
                row["symbol"] = symbol
                row["status"] = "new_stock"
                row["message"] = "新建持仓，可按成本估算记账"
                row.update(current_quantity=0, current_cost=None, delta=int(row["quantity"]),
                           trade_action="buy", trade_quantity=int(row["quantity"]),
                           trade_price=row.get("cost_price"), price_source="cost")
                finish_preview(row)
            elif row.get("closing") or int(row.get("quantity") or 0) == 0:
                row["symbol"] = symbol
                row["status"] = "unchanged"
                row["message"] = "本来就无持仓"
                finish_preview(row)
            else:
                row["status"] = "unresolved"
                row["message"] = "截图没有代码，且名称无法匹配"
                finish_preview(row)
            continue
        row["symbol"] = stock.symbol
        row["name"] = row.get("name") or stock.name
        position = (
            db.query(Position)
            .filter(Position.account_id == account.id, Position.stock_id == stock.id)
            .first()
        )
        row["current_quantity"] = int(position.quantity or 0) if position is not None else None
        row["current_cost"] = round(float(position.cost_price or 0), 4) if position is not None else None
        row["delta"] = 0
        row["trade_action"] = ""
        row["trade_quantity"] = 0
        row["trade_price"] = None
        row["price_source"] = ""

        target_qty = int(row.get("quantity") or 0)
        target_cost = float(row.get("cost_price") or 0)
        last_price = float(row.get("last_price") or 0)

        if row.get("closing") or target_qty == 0:
            # 截图里持仓为 0：已清仓；PanWatch 有旧持仓就标记为清仓
            if position is not None:
                old_qty = int(position.quantity or 0)
                row["status"] = "close"
                row["delta"] = -old_qty
                row["trade_action"] = "sell"
                row["trade_quantity"] = old_qty
                row["trade_price"] = round(last_price, 4) if last_price > 0 else None
                row["price_source"] = "last_price" if last_price > 0 else ""
                row["message"] = "截图显示已清仓" + ("" if last_price > 0 else "，请填写卖价")
            else:
                row["status"] = "unchanged"
                row["message"] = "本来就无持仓"
            finish_preview(row)
            continue

        if position is None or not position.quantity:
            row["status"] = "create"
            row["delta"] = target_qty
            row["trade_action"] = "buy"
            row["trade_quantity"] = target_qty
            row["trade_price"] = target_cost
            row["price_source"] = "cost"
            row["message"] = "新建持仓，可按成本估算记账"
            finish_preview(row)
            continue

        old_qty = int(position.quantity or 0)
        old_cost = float(position.cost_price or 0)
        delta = target_qty - old_qty
        row["delta"] = delta
        if delta > 0:
            # 加仓价用「截图成本 - 原成本」反推：Q2*C2 = Q1*C1 + ΔQ*P
            implied = (target_qty * target_cost - old_qty * old_cost) / delta
            if 0.001 <= implied <= 100000:
                price, source = round(implied, 4), "implied_cost"
            elif last_price > 0:
                price, source = round(last_price, 4), "last_price"
            else:
                price, source = round(target_cost, 4), "cost"
            row["status"] = "add"
            row["trade_action"] = "buy"
            row["trade_quantity"] = delta
            row["trade_price"] = price
            row["price_source"] = source
            row["message"] = f"加仓 {delta} 股"
        elif delta < 0:
            # 减仓价取截图现价；清仓/截图没有现价时必须由用户填写，不能拿成本价冒充实卖价
            price = last_price if last_price > 0 else None
            row["status"] = "reduce"
            row["trade_action"] = "sell"
            row["trade_quantity"] = -delta
            row["trade_price"] = round(price, 4) if price is not None and price > 0 else None
            row["price_source"] = "last_price" if price else ""
            row["message"] = f"减仓 {-delta} 股" + ("" if price else "，请填写卖价")
        else:
            same_cost = abs(old_cost - target_cost) <= 0.0005
            row["status"] = "unchanged" if same_cost else "update"
            row["message"] = "" if same_cost else "仅成本变化，不生成交易"
        finish_preview(row)
    return rows


def _summary(rows: list[dict]) -> dict:
    summary = {"total": len(rows)}
    for row in rows:
        status = row.get("status") or ("ok" if row.get("ok") else "invalid")
        summary[status] = summary.get(status, 0) + 1
    return summary


async def extract_from_image(
    image_bytes: bytes,
    *,
    mode: str,
    db: Session,
    account: Account,
    model_id: int | None = None,
) -> dict:
    """识别截图并返回预览（不写库）。"""
    requested_mode = mode if mode in MODES else "positions"
    mode = requested_mode
    if not image_bytes:
        raise ScreenshotError("没有收到图片内容")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ScreenshotError("图片太大（上限 15MB），请压缩后再试")

    payload = await _recognize(image_bytes, mode, db, model_id)
    auto_switched = False
    first_broker = _extract_broker(payload)
    detected = _detect_screenshot_mode(payload, mode)
    if detected:
        first_has_rows = isinstance(payload.get("rows"), list) and bool(payload.get("rows"))
        retry: dict | None = None
        try:
            retry = await _recognize(image_bytes, detected, db, model_id)
        except ScreenshotError as exc:
            logger.warning("截图自动切换为 %s 识别失败: %s", detected, exc)
        if retry is not None:
            retry_has_rows = isinstance(retry.get("rows"), list) and bool(retry.get("rows"))
            if retry_has_rows or not first_has_rows:
                payload = retry
                mode = detected
                auto_switched = True

    raw_rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    hint = str(payload.get("hint") or "").strip()

    account_summary: dict = {}
    broker = _extract_broker(payload) or first_broker
    if mode == "positions":
        rows = normalize_holdings(raw_rows)
        rows = _annotate_positions(db, rows, account)
        account_summary = normalize_summary(payload.get("summary"))
        if broker and not account_summary.get("broker"):
            account_summary["broker"] = broker
    else:
        rows = normalize_trades(raw_rows)
        rows = trade_ingest.annotate_rows(db, rows, account=account)
    broker_warning = _broker_warning(broker, account)

    warnings: list[str] = []
    if hint:
        warnings.append(hint)
    if broker_warning:
        warnings.append(broker_warning)
    if not rows:
        warnings.append("没有识别到有效数据行，请确认截图类型与清晰度")

    extra = {}
    if mode == "positions":
        from src.modules.portfolio.screenshot_sync import agent_plan, missing_positions, state_hash
        missing = _annotate_positions(db, missing_positions(db, account, rows), account)
        extra = {"missing_rows": missing, "expected_state_hash": state_hash(db, account),
                 "agent_plan": agent_plan(db, account, rows),
                 "agent_plan_full": agent_plan(db, account, rows + missing)}
    return {
        **extra,
        "ok": bool(rows),
        "mode": mode,
        "requested_mode": requested_mode,
        "auto_switched": auto_switched,
        "rows": rows,
        "summary": _summary(rows),
        "account_summary": account_summary,
        "broker_warning": broker_warning,
        "hint": hint,
        "warnings": warnings,
        "model": "",
        "account": {"id": account.id, "name": account.name},
    }


def apply_positions(
    db: Session, *, account: Account, rows: list[dict], remove_missing: bool = False,
    available_funds: float | None = None, record_trades: bool = False,
    sync_agents: bool = False, missing_rows: list[dict] | None = None,
    expected_state_hash: str = "", trade_date: str | None = None,
    account_summary: dict | None = None, snapshot_date: str | None = None,
) -> dict:
    """确认预览后一次性提交持仓、流水、资金与 Agent；出错则全部回滚。"""
    from src.modules.portfolio.screenshot_sync import apply_snapshot
    return apply_snapshot(
        db, account=account, rows=rows, remove_missing=remove_missing,
        available_funds=available_funds, record_trades=record_trades,
        sync_agents=sync_agents, missing_rows=missing_rows,
        expected_state_hash=expected_state_hash, trade_date=trade_date,
        account_summary=account_summary, snapshot_date=snapshot_date,
    )
