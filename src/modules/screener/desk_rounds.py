"""Ten-minute evidence windows and append-only AI reviews of frozen peer groups."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta, timezone
import json
import logging

from sqlalchemy import bindparam, text

from src.modules.screener import desk
from src.modules.screener.engine import _is_limit_up
from src.platform.persistence.database import SessionLocal
from src.platform.scheduling.trading_calendar import is_trading_day

log = logging.getLogger(__name__)


def minute_number(clock):
    value = clock.replace(":", "")
    return int(value[:2]) * 60 + int(value[2:4])


def minute_quote(symbol, day, slot):
    from src.platform.marketdata.marketdata_client import get_market_data
    points, prev = get_market_data().intraday(symbol, market="CN")
    if not prev or prev <= 0:
        return None
    end = minute_number(slot)
    valid = sorted((p for p in points if getattr(p, "trade_date", "") == day.replace("-", "")
                    and p.price > 0 and minute_number(p.time) <= end
                    and (570 <= minute_number(p.time) <= 690 or 780 <= minute_number(p.time) <= 900)),
                   key=lambda p: p.time)
    if not valid or end - minute_number(valid[-1].time) > (0 if end == 900 else 2):
        return None
    window = []
    events = []
    previous = None
    for p in valid:
        at = _is_limit_up(symbol, p.price, prev)
        clock = p.time.replace(":", "")
        if minute_number(clock) > end - 10:
            window.append([clock, p.price, p.volume, p.amount])
        if previous is not None and previous != at:
            events.append({"at": clock, "event": "分钟价触及涨停" if at else "分钟价离开涨停"})
        previous = at
    last = valid[-1]
    return {"symbol": symbol, "time": last.time, "price": last.price,
            "open": valid[0].price, "high": max(p.price for p in valid),
            "low": min(p.price for p in valid), "volume": last.volume, "amount": last.amount,
            "pct": round((last.price / prev - 1) * 100, 2), "at_limit": previous,
            "minute_window": window, "events": events}


def theme_cycle(history):
    """Consecutive completed sessions; require a witnessed round boundary."""
    active = seen = known = False
    zeros = 0
    previous = None
    state = "历史不足"
    for row in history:
        if row is None:
            previous = None
            active = seen = known = False
            zeros = 0
            state = "证据不足"
            continue
        count, front = row
        zeros = zeros + 1 if count == 0 else 0
        if zeros >= 2:
            active = seen = False
            known = True
        if known and not active and previous and count >= 3 and count > previous[0]:
            active = True
            state = "启动"
        elif active and previous and count < previous[0] and previous[1] - front["sealed"] and not seen:
            state = "首次分歧"
            seen = True
        else:
            state = "分歧后" if active and seen else "扩散观察" if active else "待启动" if known else "历史不足"
        previous = (count, front["leaders"])
    return state


def closing_themes(day, groups):
    codes = {g["theme_code"] for g in groups if g["theme_code"]}
    if not codes:
        return {}
    from sqlalchemy import bindparam
    with SessionLocal() as db:
        days = [r[0] for r in db.execute(text(
            "SELECT trade_date FROM limit_up_pool_runs WHERE trade_date<=:d ORDER BY trade_date DESC LIMIT 60"
        ), {"d": day})][::-1]
        if not days or days[-1] != day:
            return {}
        # Missing sessions interrupt a cycle rather than silently glue fragments together.
        start, end = date.fromisoformat(days[0]), date.fromisoformat(day)
        days = [session.isoformat() for i in range((end-start).days+1)
                if is_trading_day("CN", session := start+timedelta(days=i))]
        # Missing daily topic membership or pool history must break the sequence.
        indexed = set(db.execute(text("SELECT DISTINCT trade_date FROM screener_concept_members WHERE trade_date BETWEEN :s AND :d"),
                                 {"s": days[0], "d": day}).scalars())
        pooled = set(db.execute(text("SELECT trade_date FROM limit_up_pool_runs WHERE trade_date BETWEEN :s AND :d AND source NOT IN ('none', 'empty')"),
                                {"s": days[0], "d": day}).scalars())
        stmt = text("""SELECT c.concept_code,c.trade_date,p.symbol,p.limit_up_days FROM screener_concept_members c
                    LEFT JOIN limit_up_pool p ON c.symbol=p.symbol AND c.trade_date=p.trade_date
                    WHERE c.concept_code IN :codes AND c.trade_date BETWEEN :s AND :d
                    GROUP BY c.concept_code,c.trade_date,p.symbol,p.limit_up_days""").bindparams(bindparam("codes", expanding=True))
        observations = {}
        for code, session, symbol, height in db.execute(stmt, {"codes": sorted(codes), "s": days[0], "d":day}):
            members = observations.setdefault((code, session), {})
            if symbol:
                members[symbol] = height or 1
    result = {}
    for code in codes:
        history = []
        for d in days:
            members = observations.get((code, d))
            if members is None or d not in indexed or d not in pooled:
                history.append(None)
            else:
                high = max(members.values(), default=0)
                history.append((len(members), {"sealed": set(members), "leaders": {s for s in members if members[s] == high}}))
        result[code] = theme_cycle(history)
    return result


def comparison_metrics(day, members):
    """Use same-day settled data. Never attach the day's closing fields to an intraday round."""
    from sqlalchemy import select
    from src.platform.persistence.models import DailyBar, LimitUpPool, ScreenerSnapshot

    symbols = [member["symbol"] for member in members]
    if not symbols:
        return {}
    result = {symbol: {} for symbol in symbols}
    with SessionLocal() as db:
        rows = db.scalars(select(DailyBar).where(DailyBar.trade_date == day, DailyBar.symbol.in_(symbols)))
        for row in rows:
            result[row.symbol].update(open=row.open, high=row.high, low=row.low, close=row.close,
                                      volume=row.volume, amount=row.amount)
        snapshots = db.scalars(select(ScreenerSnapshot).where(
            ScreenerSnapshot.trade_date == day, ScreenerSnapshot.market == "CN",
            ScreenerSnapshot.symbol.in_(symbols)))
        for row in snapshots:
            fields = result[row.symbol]
            # A same-session quote's capitalization and price imply the float.
            # Use the settled volume only; daily_bars volume is stored in lots.
            if fields.get("volume") is not None and row.float_mv and row.price and row.float_mv > 0 and row.price > 0:
                fields["turnover"] = round(fields["volume"] * 10000 * row.price / row.float_mv, 2)
                fields["turnover_estimated"] = True
            # Intraday snapshots cannot provide final amounts or reported turnover.
            updated = row.updated_at
            if not updated:
                continue
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            close = updated.astimezone(desk.local_now().tzinfo)
            if close.date().isoformat() != day or close.hour < 15:
                continue
            if fields.get("amount") is None:
                fields["amount"] = row.amount
            if row.turnover_rate is not None:
                fields.update(turnover=row.turnover_rate, turnover_estimated=False)
        limit_up = db.scalars(select(LimitUpPool).where(
            LimitUpPool.trade_date == day, LimitUpPool.symbol.in_(symbols)))
        for row in limit_up:
            fields = result[row.symbol]
            fields.update(level=row.limit_up_days, first_seal=row.first_seal_time or None,
                          seal_fund=row.seal_fund)
            for key, value in (("amount", row.amount), ("turnover", row.turnover_rate)):
                if value is not None:
                    fields[key] = value
            if row.turnover_rate is not None:
                fields["turnover_estimated"] = False
            if row.first_seal_time and (row.raw or {}).get("break_count_available") is not False:
                fields["breaks"] = row.break_count
            fields["last_seal"] = (row.raw or {}).get("last_seal_time")
    return result


def daily_close_quotes(trade_date, observation_date, symbols):
    if not symbols:
        return {}
    query = text("""
        SELECT a.symbol, a.close, b.close AS previous_close
        FROM daily_bars a JOIN daily_bars b ON a.symbol = b.symbol
        WHERE a.symbol IN :symbols AND a.trade_date = :observation
          AND b.trade_date = :entry AND a.volume > 0 AND a.close > 0 AND b.close > 0
    """).bindparams(bindparam("symbols", expanding=True))
    with SessionLocal() as db:
        return {
            symbol: {"symbol": symbol, "price": close, "pct": round((close / prev - 1) * 100, 2),
                     "at_limit": _is_limit_up(symbol, close, prev), "events": []}
            for symbol, close, prev in db.execute(query, {
                "symbols": sorted(symbols), "observation": observation_date, "entry": trade_date,
            })
        }


def candidate_changes(pool, now):
    """Latest observed change per candidate; use settled closes where available."""
    day = pool["observation_date"]
    today = now.date().isoformat()
    if day > today:
        return {}
    entry = pool["trade_date"]
    symbols = {symbol for group in pool["groups"] for symbol in group["candidates"]}
    if not symbols:
        return {}
    after_close = day < today or now.hour >= 15
    changes = {}
    for record in desk.records(entry, "round"):
        slot = record["observed"]
        if record["data"].get("date") != day or day == today and slot > now.strftime("%H:%M"):
            continue
        for symbol, quote in (record["data"].get("quotes") or {}).items():
            if symbol in symbols and quote.get("pct") is not None:
                changes[symbol] = {"pct": quote["pct"], "time": slot, "source": "close" if slot == "15:00" else "intraday"}
    if after_close:
        unsettled = symbols - {symbol for symbol, change in changes.items() if change["source"] == "close"}
        for record in desk.records(entry, "eod"):
            if record["data"].get("date") != day:
                continue
            for symbol, quote in (record["data"].get("quotes") or {}).items():
                if symbol in unsettled and quote.get("pct") is not None:
                    changes[symbol] = {"pct": quote["pct"], "time": "15:00", "source": "close"}
                    unsettled.remove(symbol)
        for symbol, quote in daily_close_quotes(entry, day, unsettled).items():
            changes[symbol] = {"pct": quote["pct"], "time": "15:00", "source": "close"}
    return changes


def reconstruct(pool, group):
    """Daily bars support closing outcomes only. Do not synthesize intraday events."""
    day = pool["observation_date"]
    if day > desk.local_now().date().isoformat() or day == desk.local_now().date().isoformat() and desk.local_now().hour < 15:
        return None
    prior = desk.records(pool["trade_date"], "eod", group["key"])
    if prior:
        return prior[-1]
    quotes = daily_close_quotes(pool["trade_date"], day, {member["symbol"] for member in group["members"]})
    if not quotes:
        return None
    status = ("断板后观察" if group["mode"] == "weak_to_strong"
              else "回调弱转强观察" if group["mode"] == "weak_pullback"
              else desk.group_result(group["members"], quotes, True))
    data = {"date":day,"time":"15:00","theme":group["theme"],"members":group["members"],"quotes":quotes,
            "status":status,
            "cycle":closing_themes(day,[group]).get(group["theme_code"],"资料不足"),"reconstructed":True,"follow":{}}
    if len(quotes)==len(group["members"]):
        desk.save(pool["trade_date"],"eod",group["key"],"15:00",data)
    return {"observed":"15:00","visible":desk.local_now().isoformat(timespec="seconds"),"data":data}


async def review(semaphore, pool_day, group_key, slot, evidence, previous):
    from src.platform.ai.ai_failover import get_configured_failover_client
    if any(
        r["observed"] == slot for r in desk.records(pool_day, "ai", group_key)
    ):
        return
    payload = {**evidence, "previous_review": previous}
    async with semaphore:
        try:
            with SessionLocal() as db:
                client = get_configured_failover_client(db)
                answer = await asyncio.wait_for(client.chat(
                    "你是盘中候选池研究助手，只依据截至所给时点的证据。"
                    "请按「较上一轮：」「同组强弱：」「风险：」「下一观察：」四行输出，每行一句。"
                    "所有股票使用 members 提供的股票简称加括号代码，如「股票简称（代码）」，"
                    "证据不足时说明原因。用日常语言解释触板和回落，避免20cm、炸板等行话。"
                    "分钟触及涨停价不代表封单稳定或可以成交。总共不超过220字。",
                    json.dumps(payload, ensure_ascii=False), temperature=0.15), 55)
            if answer and answer.strip():
                desk.save(pool_day, "ai", group_key, slot, {"text": answer.strip(), "slot": slot})
        except Exception:
            log.exception("候选组研判失败 %s %s", group_key, slot)


def follow_window(quote, peers, slot):
    """Minute observations only; count each other symbol once within each window."""
    touches = [e for e in quote["events"] if e["event"] == "分钟价触及涨停"]
    if not touches:
        return None
    at = minute_number(touches[-1]["at"])
    if minute_number(slot) < at + 10 or 680 < at < 780 or at > 890:
        return None
    before, after = set(), set()
    for sym, peer in peers.items():
        if sym == quote["symbol"]:
            continue
        for event in peer["events"]:
            if event["event"] != "分钟价触及涨停":
                continue
            delta = minute_number(event["at"]) - at
            if -10 <= delta < 0:
                before.add(sym)
            if 0 < delta <= 10:
                after.add(sym)
    return {"at": touches[-1]["at"], "before": len(before), "after": len(after),
            "covered": len(peers) - int(quote["symbol"] in peers)}


def seal_events(day, slot):
    """Source-reported first/latest seals. Missing intermediate re-seals stay unknown."""
    from src.platform.marketdata.marketdata_client import get_market_data
    try:
        feed = get_market_data().zt_pool(date=day.replace("-", ""), limit=300)
    except Exception:
        log.warning("当轮封板事件源不可用")
        return {}
    events = {}
    end = slot.replace(":", "") + "00"
    for row in feed:
        first = str(row.first_seal_time or "").replace(":","")
        last = str(getattr(row, "last_seal_time", "") or "").replace(":","")
        stamps = []
        if len(first)==6 and "092500" <= first <= end:
            stamps.append({"at":first,"event":"首封"})
        if len(last)==6 and first < last <= end and row.break_count:
            stamps.append({"at":last,"event":"回封"})
        if stamps:
            events[row.code] = stamps
    return events


def seal_response(symbol, event_map, members, slot):
    events = event_map.get(symbol) or []
    if not events:
        return None
    # Do not emit a complete 10-minute window across the lunch break or overnight.
    when = events[-1]["at"]
    start = minute_number(when)
    if (start < 570 or 680 < start < 780 or start > 890 or
            minute_number(slot)*60 < start*60 + int(when[4:6]) + 600):
        return None
    anchor = start*60 + int(when[4:6])
    def counts(universe):
        before, after = set(), set()
        for sym in universe:
            if sym==symbol:
                continue
            for e in event_map.get(sym, []):
                at = e["at"]
                delta = minute_number(at)*60 + int(at[4:6]) - anchor
                if -600 <= delta < 0: before.add(sym)
                if 0 < delta <= 600: after.add(sym)
        return len(before),len(after)
    before,after = counts(members)
    market_before,market_after = counts(event_map)
    return {"at":when,"before":before,"after":after,"market_before":market_before,
            "market_after":market_after,"source":"涨停池可见首封/回封"}


def collect(now=None):
    now = now or desk.local_now()
    day, slot = now.date().isoformat(), now.strftime("%H:%M")
    n = minute_number(slot)
    if not is_trading_day("CN", now.date()) or not (570 < n <= 690 or 780 < n <= 900) or n % 10:
        return
    with SessionLocal() as db:
        pool_day = db.scalar(text("SELECT max(day) FROM screener_desk_archive WHERE kind='pool' AND day<:d AND version=:v"), {"d": day, "v":desk.VERSION})
    if not pool_day or desk.following(pool_day) != day:
        return
    pools = desk.records(pool_day, "pool")
    if not pools:
        return
    pool = pools[0]["data"]
    if pools[0]["visible"][:16] > f"{day}T{slot}":
        return
    groups = pool["groups"]
    symbols = {m["symbol"] for g in groups for m in g["members"]}
    # Prioritize yesterday's active front. Include other tracked groups' members
    # in the theme response count, and publish the coverage denominator.
    def fetch(symbol):
        try:
            return symbol, minute_quote(symbol, day, slot)
        except Exception:
            log.warning("分钟数据缺失 %s", symbol)
            return symbol, None
    with ThreadPoolExecutor(max_workers=5) as executor:
        quotes = {s: q for s, q in executor.map(fetch, sorted(symbols)) if q}
    if not quotes:
        return
    seals = seal_events(day, slot)
    market = {"reported_seals":len(seals), "baseline_stage":pool["market_stage"]}
    if slot == "15:00":
        from src.modules.screener.limit_up_service import get_pool
        try:
            get_pool(day, refresh=True)
        except Exception:
            log.exception("收盘涨停池更新失败")
    themes = closing_themes(day, groups) if slot == "15:00" else {}
    tasks = []
    for group in groups:
        key = group["key"]
        members = group["members"]
        found = {m["symbol"]: quotes[m["symbol"]] for m in members if m["symbol"] in quotes}
        if not found:
            continue
        companions = pool["companions"].get(group["theme_code"], [])
        peers = {s: quotes[s] for s in companions if s in quotes}
        status = ("断板后观察" if group["mode"] == "weak_to_strong"
                  else "回调弱转强观察" if group["mode"] == "weak_pullback"
                  else desk.group_result(members, found, slot == "15:00"))
        for sym,q in found.items():
            q["seal_events"] = seals.get(sym, [])
        evidence = {"market":market,"date": day, "time": slot, "status": status, "members": members, "quotes": found,
                    "theme": group["theme"], "cycle": themes.get(group["theme_code"], "待收盘核对"),
                    "theme_count": len(companions), "covered": len(peers),
                    "follow": {s: seal_response(s,seals,companions,slot) if seals else follow_window(q, peers, slot) for s,q in found.items()}}
        desk.save(pool_day, "round", key, slot, evidence)
        interval = desk.cadence(key)
        changed = any(any(n-10 < minute_number(e["at"]) <= n and e["event"]=="回封"
                          for e in seals.get(sym, [])) for sym in found)
        if interval and (n % interval == 0 or changed):
            previous = desk.records(pool_day, "ai", key)
            compact = {**evidence, "quotes": {s: {k: v for k,v in q.items() if k not in ("minute_window","events")} |
                       {"recent_events": q["events"][-3:]} for s,q in found.items()}}
            tasks.append((pool_day, key, slot, compact, previous[-1]["data"]["text"] if previous else "首次"))
    async def run():
        sem = asyncio.Semaphore(4)
        await asyncio.gather(*(review(sem, *args) for args in tasks))
    asyncio.run(run())


def register(scheduler):
    scheduler.add_job(collect, "cron", day_of_week="mon-fri", hour="9-11,13-15", minute="*/10",
                      second=12, timezone="Asia/Shanghai", id="candidate_desk_rounds",
                      replace_existing=True, coalesce=True, max_instances=1, misfire_grace_time=45)
