"""题材合成表：内置默认 + 用户/AI 新增（持久化在 AppSettings）。

东财概念是一级粗粒度（562 个），打板用的题材更细（国产芯片 / AI硬件 / 半导体设备…）。
这里把若干概念合成一个题材，用于「今日强势板块」展示与天梯筛选：
- union：成员取并集（去重）
- 涨停家数 = 题材成员 ∩ 当日涨停

用户新增的题材按名称覆盖同名内置题材。
"""

from __future__ import annotations

SETTINGS_KEY = "screener_topics"

# name: 题材名（展示用）
# concepts: 参与的东财概念名（必须与 concept_index.fetch_concept_boards 的名称一致）
# intersect: True 表示取交集（用于「设备」这类子集题材）
DEFAULT_TOPICS: list[dict] = [
    {"name": "国产芯片", "concepts": [
        "芯片概念", "存储芯片", "汽车芯片", "中芯概念", "MCU芯片",
        "第三代半导体", "第四代半导体", "碳化硅", "光刻机", "光刻胶",
        "EDA概念", "先进封装", "高带宽内存",
    ]},
    {"name": "AI算力芯片", "concepts": ["AI芯片", "CPO概念", "高带宽内存", "先进封装"]},
    {"name": "AI硬件", "concepts": [
        "PCB", "液冷服务器", "光通信模块", "铜缆高速连接", "CPO概念", "存储芯片",
    ]},
    {"name": "半导体设备", "concepts": ["光刻机", "光刻胶", "先进封装", "第三代半导体", "MCU芯片", "碳化硅"]},
    {"name": "华为昇腾", "concepts": ["华为昇腾", "华为海思", "华为鲲鹏", "华为欧拉", "鸿蒙概念"]},
    {"name": "华为链", "concepts": ["华为概念", "华为汽车", "荣耀概念"]},
    {"name": "算力租赁", "concepts": ["算力租赁", "智算中心（AIDC）", "数据中心"]},
    {"name": "算力", "concepts": ["算力概念", "东数西算", "云计算", "边缘计算"]},
    {"name": "人形机器人", "concepts": ["人形机器人", "机器人执行器", "减速器", "PEEK材料概念"]},
    {"name": "机器人", "concepts": ["机器人概念", "机器人执行器", "减速器", "机器视觉"]},
    {"name": "光通信", "concepts": ["光纤概念", "光通信模块", "铜缆高速连接", "CPO概念"]},
    {"name": "存储芯片", "concepts": ["存储芯片", "高带宽内存"]},
    {"name": "消费电子", "concepts": ["消费电子概念", "AI手机", "AI眼镜", "苹果概念", "被动元件概念"]},
    {"name": "智能驾驶", "concepts": ["智能驾驶", "车联网(车路云)", "激光雷达", "汽车电子"]},
    {"name": "无人驾驶", "concepts": ["智能驾驶", "车联网(车路云)", "激光雷达"]},
    {"name": "新能源车", "concepts": [
        "新能源车", "锂电池概念", "动力电池回收", "汽车热管理", "汽车一体化压铸",
    ]},
    {"name": "固态电池", "concepts": ["固态电池", "复合集流体", "钠离子电池", "刀片电池"]},
    {"name": "光伏", "concepts": ["光伏概念", "HJT电池", "TOPCon电池", "BC电池", "钙钛矿电池"]},
    {"name": "风电", "concepts": ["风能", "海工装备", "绿色电力"]},
    {"name": "储能", "concepts": ["储能概念", "抽水蓄能", "虚拟电厂", "钒电池"]},
    {"name": "电网设备", "concepts": ["电网概念", "特高压", "智能电网", "柔性直流输电", "超超临界发电"]},
    {"name": "商业航天", "concepts": ["商业航天", "卫星互联网", "卫星导航", "航天航空"]},
    {"name": "低空经济", "concepts": ["低空经济", "飞行汽车(eVTOL)", "无人机", "通用航空"]},
    {"name": "军工", "concepts": ["军工", "军民融合", "大飞机", "航母概念", "航天航空"]},
    {"name": "稀土永磁", "concepts": ["稀土永磁", "稀缺资源", "小金属概念"]},
    {"name": "有色金属", "concepts": ["金属铜", "金属锌", "金属铅", "金属镍", "金属钴", "小金属概念"]},
    {"name": "黄金", "concepts": ["黄金概念", "稀缺资源"]},
    {"name": "创新药", "concepts": ["创新药", "减肥药", "创新医疗服务", "单抗概念", "生物疫苗"]},
    {"name": "中药", "concepts": ["中药概念", "独家药品", "特色药"]},
    {"name": "白酒", "concepts": ["白酒", "酿酒概念"]},
    {"name": "大金融", "concepts": ["券商概念", "参股券商", "参股保险", "参股银行"]},
    {"name": "消费", "concepts": ["新消费", "旅游概念", "零售概念", "白酒", "预制菜概念"]},
    {"name": "农业", "concepts": ["农业种植", "农机", "猪肉概念", "鸡肉概念", "粮食概念"]},
    {"name": "可控核聚变", "concepts": ["可控核聚变", "核能核电", "超导概念"]},
]

# 兼容旧引用
TOPICS = DEFAULT_TOPICS


def _db():
    from src.platform.persistence.database import SessionLocal

    return SessionLocal()


def load_user_topics() -> list[dict]:
    from src.platform.persistence.models import AppSettings

    db = _db()
    try:
        row = db.query(AppSettings).filter(AppSettings.key == SETTINGS_KEY).first()
    finally:
        db.close()
    if not row or not row.value:
        return []
    try:
        import json

        data = json.loads(row.value)
    except Exception:  # noqa: BLE001
        return []
    items = data if isinstance(data, list) else data.get("items") if isinstance(data, dict) else []
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        concepts = [str(c) for c in (item.get("concepts") or []) if str(c).strip()]
        if name and concepts:
            out.append({"name": name, "concepts": concepts, "user": True})
    return out


def save_user_topics(items: list[dict]) -> list[dict]:
    import json

    from src.platform.persistence.models import AppSettings

    cleaned = []
    for item in items:
        name = str(item.get("name") or "").strip()
        concepts = [str(c).strip() for c in (item.get("concepts") or []) if str(c).strip()]
        if name and concepts:
            cleaned.append({"name": name, "concepts": concepts})
    db = _db()
    try:
        row = db.query(AppSettings).filter(AppSettings.key == SETTINGS_KEY).first()
        payload = json.dumps(cleaned, ensure_ascii=False)
        if row:
            row.value = payload
        else:
            db.add(AppSettings(key=SETTINGS_KEY, value=payload))
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        raise
    finally:
        db.close()
    return cleaned


def load_topics() -> list[dict]:
    """内置 + 用户；同名时用户覆盖内置。"""
    user = {item["name"]: item for item in load_user_topics()}
    out = []
    for item in DEFAULT_TOPICS:
        merged = user.get(item["name"])
        out.append({**item, **({"concepts": merged["concepts"], "user": True} if merged else {})})
    for name, item in user.items():
        if name not in {row["name"] for row in DEFAULT_TOPICS}:
            out.append(item)
    return out


def topic_names() -> list[str]:
    return [item["name"] for item in load_topics()]


def find_topic(name: str) -> dict | None:
    target = (name or "").strip()
    if not target:
        return None
    for item in load_topics():
        if item["name"] == target:
            return item
    return None


def _concept_sets(trade_date: str) -> dict[str, set[str]]:
    from sqlalchemy import text

    db = _db()
    try:
        rows = db.execute(
            text(
                "SELECT DISTINCT concept_name, symbol FROM screener_concept_members "
                "WHERE trade_date = :d"
            ),
            {"d": trade_date},
        ).fetchall()
    finally:
        db.close()
    out: dict[str, set[str]] = {}
    for name, symbol in rows:
        if name:
            out.setdefault(str(name), set()).add(str(symbol))
    return out


def build_topic_stats(
    trade_date: str,
    zt_codes: set[str],
    ladder: dict[str, dict] | None = None,
    *,
    topics: list[dict] | None = None,
) -> dict[str, dict]:
    """按题材统计涨停家数、成员数、最高连板与成员平均涨幅。"""
    by_name = _concept_sets(trade_date)
    ladder = ladder or {}
    out: dict[str, dict] = {}
    for topic in topics if topics is not None else load_topics():
        sets = [by_name.get(name) or set() for name in topic["concepts"]]
        sets = [item for item in sets if item]
        if not sets:
            continue
        members = set.intersection(*sets) if topic.get("intersect") else set.union(*sets)
        hits = members & zt_codes
        days = [int((ladder.get(symbol) or {}).get("limit_up_days") or 0) for symbol in hits]
        out[topic["name"]] = {
            "count": len(hits),
            "members": len(members),
            "max_days": max(days) if days else 0,
            "concepts": list(topic["concepts"]),
            "symbols": members,
            "user": bool(topic.get("user")),
        }
    return out


def topic_symbols(trade_date: str, name: str) -> set[str]:
    topic = find_topic(name)
    if not topic:
        return set()
    stats = build_topic_stats(trade_date, set(), topics=[topic])
    return (stats.get(topic["name"]) or {}).get("symbols") or set()
