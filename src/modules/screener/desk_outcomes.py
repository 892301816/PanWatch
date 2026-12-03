"""Compare candidate filters at a common decision time, with explicit non-fills."""
from collections import defaultdict
from statistics import median

from sqlalchemy import select, text

from src.modules.screener import desk
from src.modules.screener.engine import _board_limit_pct, _limit_price, _is_limit_up
from src.modules.strategy.backtest.cost_model import CostModel
from src.platform.persistence.database import SessionLocal


def outcome(db, symbol, day, dates):
    """Evaluate after a closing signal; calendars come from the market, not an individual stock."""
    later = [d for d in dates if d > day]
    if not later:
        return {}
    bars = {r.trade_date: r for r in db.execute(text("""
        SELECT trade_date,open,close,volume FROM daily_bars
        WHERE symbol=:s AND trade_date BETWEEN :day AND :end ORDER BY trade_date
    """), {"s": symbol, "day": day, "end": later[-1]})}
    base = bars.get(day)
    entry = bars.get(later[0])
    if not base or not base.close or not entry or not entry.close or not entry.volume:
        return {"entry_mode": "missing", "entry_date": later[0]}
    result = {"entry_date": later[0], "next_pct": round((entry.close / base.close - 1)*100, 2),
              "next_limit_up": int(_is_limit_up(symbol, entry.close, base.close))}
    if not entry.open or _is_limit_up(symbol, entry.open, base.close):
        return {**result, "entry_mode": "v2_no_fill"}
    model = CostModel()
    qty = max(100, int(10000 / entry.open / 100)*100)
    buy = model.fill("buy", entry.open, qty)
    result.update(entry_mode="v2_open", entry_price=buy.fill_price)
    prev = entry.close
    for session in later[1:]:
        bar = bars.get(session)
        if not bar or not bar.open or not bar.volume:
            continue
        if bar.open > _limit_price(prev, -_board_limit_pct(symbol)) + 1e-6:
            sell = model.fill("sell", bar.open, qty)
            result.update(exit_date=session, exit_price=sell.fill_price,
                          pnl_pct=round((sell.cash_delta / -buy.cash_delta - 1)*100, 3))
            break
        prev = bar.close or prev
    return result


def evaluate(start, end, split=None):
    """Use the same observation-day close as the decision time for A through D."""
    with SessionLocal() as db:
        dates = list(db.scalars(text("SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date")))
        pools = db.scalars(select(desk.DeskArchive).where(desk.DeskArchive.kind == "pool",
                           desk.DeskArchive.version == desk.VERSION, desk.DeskArchive.day.between(start, end))).all()
        buckets = defaultdict(dict)
        for record in pools:
            pool = record.data
            day = pool["observation_date"]
            if day > end or split and day < split:
                continue
            rounds = {r.key:r.data for r in db.scalars(select(desk.DeskArchive).where(
                desk.DeskArchive.day==record.day, desk.DeskArchive.kind=="round", desk.DeskArchive.observed=="15:00",
                desk.DeskArchive.version==desk.VERSION))}
            if day not in dates:
                continue
            cache = {}
            for g in pool["groups"]:
                r = rounds.get(g["key"])
                if not r or r.get("cycle") in ("历史不足","待收盘核对"):
                    from src.modules.screener.desk_rounds import reconstruct
                    closing = reconstruct(pool,g)
                    if closing:
                        r = {**(r or {}), **{k:v for k,v in closing["data"].items() if k not in ("follow","quotes")}} if r else closing["data"]
                market_ok = pool["market_stage"] in ("修复","发酵","分歧")
                first = bool(r and r["cycle"] == "首次分歧" and market_ok)
                for symbol in g["candidates"]:
                    identity = (day, symbol)
                    for layer, keep in [
                        ("A 基础池", True),
                        ("B 首次分歧", first),
                        ("C 同组胜出", first and "唯一晋级" in r["status"] and
                         r["quotes"].get(symbol, {}).get("at_limit")),
                        ("D 回封后跟随", first and "唯一晋级" in r["status"] and
                         r["quotes"].get(symbol, {}).get("at_limit") and (r["follow"].get(symbol) or {}).get("after",0)>0)
                    ]:
                        source = "日终重建" if pool["reconstructed"] else "实时归档"
                        key = (g["mode"], source, layer)
                        bucket = buckets[key]
                        if keep and identity not in bucket:
                            if identity not in cache:
                                cache[identity] = outcome(db, symbol, day, dates)
                            bucket[identity] = cache[identity]
    result = []
    for (mode, source, layer), sample in sorted(buckets.items()):
        rows = list(sample.values())
        observed = [r for r in rows if r.get("next_pct") is not None]
        traded = [r for r in rows if r.get("entry_price")]
        pnl = sorted(r["pnl_pct"] for r in traded if "pnl_pct" in r)
        result.append(dict(mode=mode, source=source, layer=layer, count=len(rows), days=len({d for d,s in sample}),
                           observed=len(observed), fills=len(traded), exited=len(pnl),
                           promotion=round(sum(r["next_limit_up"] for r in observed)*100/len(observed),2) if observed else None,
                           median=median(pnl) if pnl else None, p10=pnl[int(.1*(len(pnl)-1))] if pnl else None))
    for row in result:
        base = next((x for x in result if x["mode"]==row["mode"] and x["source"]==row["source"] and x["layer"].startswith("A")),None)
        row["excluded"] = (base["count"] - row["count"]) if base else 0
        row["lift"] = round(row["promotion"]-base["promotion"],2) if base and row["promotion"] is not None and base["promotion"] is not None else None
    return {"version":desk.VERSION, "groups":result, "decision":"观察日收盘", "cost":"CostModel 默认费用、5bps 双边滑点"}
