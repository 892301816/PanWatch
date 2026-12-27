"""数据源能力说明（数据源页「可获取」文案的唯一来源）。

每个内置 (type, provider) 都说明能拿到哪些数据、覆盖哪些市场/周期以及已知缺口，
让用户不必翻代码或配置 JSON 才能判断某个源是否适合自己。新增 provider 时在
``SOURCE_CAPABILITIES`` 里补一行；自定义源可回退到 config.description。
"""
from __future__ import annotations

TYPE_CAPABILITY_FALLBACK: dict[str, str] = {
    "quote": "实时行情快照（字段取决于具体 provider）",
    "kline": "K 线数据（周期与市场取决于具体 provider）",
    "news": "个股新闻 / 公司公告（字段取决于具体 provider）",
    "flash_news": "7×24 市场快讯（字段取决于具体 provider）",
    "events": "公告事件日历",
    "capital_flow": "资金流向数据",
    "fundamentals": "估值与财务指标",
    "dragon_tiger": "龙虎榜数据",
    "margin": "融资融券数据",
    "shareholders": "股东户数数据",
    "dividend": "分红送转数据",
    "northbound": "北向资金数据",
    "chart": "K 线截图",
    "discovery": "板块/热门榜单",
}

SOURCE_CAPABILITIES: dict[tuple[str, str], str] = {
    # 新闻 / 公告
    ("news", "xueqiu"): "个股新闻：按股票代码/名称聚合的雪球资讯，返回标题、摘要、发布时间、原文链接与关联股票（需登录 Cookie）",
    ("news", "eastmoney_news"): "个股新闻：东方财富资讯搜索，返回标题、摘要、发布时间、原文链接，并关联到查询的股票代码；覆盖 A 股",
    ("news", "eastmoney"): "公司公告：东方财富公告库，返回公告标题、公告类型、发布时间、证券代码与公告原文链接；覆盖 A 股",
    ("news", "cninfo"): "公司公告：巨潮资讯（交易所指定信息披露平台），返回公告标题、发布时间、证券代码与 PDF 原文链接；覆盖 A 股，与东财公告互备",
    # 快讯
    ("flash_news", "cls"): "7×24 全市场快讯：财联社电报，含标题、正文、发布时间、重要级别、关联股票代码与原文链接；免 key",
    ("flash_news", "sina"): "7×24 全市场快讯：新浪财经直播，含正文、发布时间与关联股票（ext.stocks）；免 key",
    ("flash_news", "eastmoney"): "7×24 全市场快讯：东方财富 np-weblist，含标题、摘要、发布时间；与财联社互备",
    ("flash_news", "ths"): "A 股要闻：同花顺要闻/快讯，含标题、摘要、发布时间、关联股票代码与原文链接；免 key",
    ("flash_news", "jin10"): "7×24 宏观快讯：金十数据，含标题、正文、发布时间与重要标志；偏海外宏观、经济数据与公告",
    # K 线
    ("kline", "fuyao"): "A 股日 K（原始价，不复权）：开盘、最高、最低、收盘、成交量、成交额；同花顺官方 REST",
    ("kline", "tickflow"): "A 股日 K（原始价）：OHLC、成交量、成交额；TickFlow 官方 SDK（Free 档仅单标的历史）",
    ("kline", "tdxquant"): "A 股日 K：开盘、最高、最低、收盘、成交量、成交额；通达信 TdxAiData，按积分计费",
    ("kline", "mootdx"): "A 股 1/5/15/30/60 分钟 K：开盘、最高、最低、收盘、成交量（手）、成交额（元）；tdxdata 新协议，日 K 不在此源返回",
    ("kline", "tencent"): "日 K、分钟 K（1/5/15/30/60 分钟）与当日分时：A 股/港股/美股，含 OHLC、成交量、成交额（美股为复权口径）",
    ("kline", "eastmoney"): "A 股/港股日 K：开盘、最高、最低、收盘、成交量、成交额；长历史兜底，免 key",
    ("kline", "stooq"): "美股日 K：开盘、最高、最低、收盘、成交量；免 key",
    ("kline", "yahoo"): "港股/美股日 K：开盘、最高、最低、收盘、成交量；免 key，国内访问通常需代理",
    # 实时行情
    ("quote", "fuyao"): "A 股实时快照：现价、涨跌额/幅、开高低、昨收、成交量/额、换手率、量比、PE/PB、市值等；全市场批量",
    ("quote", "tdxquant"): "A 股实时快照：现价、涨跌额/幅、开高低、昨收、成交量/额，并附五档买卖盘；按积分计费",
    ("quote", "tickflow"): "A 股实时快照：现价、涨跌、开高低、成交量/额等；Free 档标的数有限",
    ("quote", "mootdx"): "A 股实时快照：现价、开高低、昨收、涨跌额/幅、累计成交量（手）、成交额（元）；不含 PE/换手率/五档",
    ("quote", "tencent"): "A 股/港股/美股实时快照：现价、涨跌额/幅、开高低、昨收、成交量/额、换手率、量比、PE、市值等",
    ("quote", "eastmoney"): "A 股实时快照：现价、涨跌幅、开高低、昨收、成交量/额、换手率、市盈率、市值等；东财 push2，逐只查询",
    ("quote", "sina"): "港股/美股实时快照：现价、涨跌额/幅、开高低、昨收、成交量/额等；免 key",
    ("quote", "yfinance"): "港股/美股实时快照：现价、涨跌、开高低、成交量等；需安装 yfinance",
    # 资金 / 市场面
    ("capital_flow", "eastmoney"): "A 股个股资金流向：主力净流入/占比、超大单/大单/中单/小单净流入及占比",
    ("capital_flow", "sina"): "A 股资金流入趋势：主力、超大单净额；无大/中/小单细分，作东财之后的第二源",
    ("events", "eastmoney"): "A 股公告事件日历：业绩预告/快报、分红、停复牌、回购、增发、减持、诉讼处罚、重组等事件，含重要性、证券代码与链接",
    ("fundamentals", "eastmoney"): "A 股/港股/美股基本面：PE/PB/PS、总市值/流通市值、股本、EPS/BPS、ROE、营收、归母净利、毛利率/净利率、同比、资产负债率、报告期",
    ("fundamentals", "tencent"): "A 股估值快照：PE、PB、总市值/流通市值；不含营收/净利等财报指标，作东财之后的估值兜底",
    ("dragon_tiger", "eastmoney"): "A 股每日龙虎榜：上榜股票、上榜原因、收盘价、涨跌幅、龙虎榜买入/卖出/净买额、换手率（市场级）",
    ("margin", "eastmoney"): "A 股个股融资融券：融资余额/买入额/偿还额、融券余额/卖出量/偿还量、两融余额、交易日",
    ("shareholders", "eastmoney"): "A 股股东户数：报告期股东户数、较上期变化、环比变化、户均持股",
    ("dividend", "eastmoney"): "A 股分红送转：除权除息日、每股派息（税前）、每 10 股送股/转增、方案进度",
    ("northbound", "ths"): "北向资金：沪股通净买入、深股通净买入、北向合计（亿元）及时间；深股通接口近期可能不稳定",
    # 题材发现 / 截图
    ("discovery", "eastmoney_bkzj"): "A 股板块/热门榜单：行业/概念板块涨跌幅、成交额、主力净流入、上涨/下跌家数、领涨股；可查板块成分股（data.eastmoney.com）",
    ("discovery", "eastmoney"): "A 股板块/热门榜单：行业/概念板块涨跌幅、成交额、主力净流入、上涨/下跌家数、领涨股；可查板块成分股（push2）",
    ("chart", "xueqiu"): "K 线截图：雪球个股日 K 页面截图（可配置视口与等待时间），用于分享/记录；需可访问雪球页面",
    ("chart", "eastmoney"): "K 线截图：东方财富个股日 K 页面截图（可配置视口与等待时间），用于分享/记录；需可访问东财页面",
}


def get_source_capability(type_: str, provider: str, config: dict | None = None) -> str:
    """返回数据源「可获取什么数据」的说明。

    内置源优先使用能力词表（比旧 config.description 更完整）；自定义源回退到
    配置里的 description，再回退到类型级通用说明。
    """
    key = (str(type_ or ""), str(provider or ""))
    if key in SOURCE_CAPABILITIES:
        return SOURCE_CAPABILITIES[key]
    desc = str((config or {}).get("description") or "").strip()
    if desc:
        return desc
    return TYPE_CAPABILITY_FALLBACK.get(key[0], "数据源能力待补充")
