"""新闻资讯 vendor:xueqiu(雪球个股新闻)/ eastmoney_news(东财个股新闻搜索)/
eastmoney(东财公告),均 markets={"CN"}。

移植自 PanWatch src/collectors/news_collector.py 的 XueqiuNewsCollector /
EastMoneyStockNewsCollector / EastMoneyNewsCollector 抓取核(端点/params/headers/
_parse_item 字段全部照搬)。原实现是 async(httpx.AsyncClient),此处改为同步 market_get。

三者均**不做 since 时间过滤**——过滤统一放 client.news() 里做(需要一个"当下"锚点,
包内不允许偷偷调无参 datetime.now()/time.time());vendor 只管抓 + 解析,失败/空一律
返回 [],不 raise(market_get 失败已自动 record_error)。

雪球端点已知被阿里云 WAF 拦截(返回 HTML 挑战页而非 JSON),与是否带 cookie 无关——
检测到 HTML/非预期结构时直接 record_error 并返回 [],不强行解析。

**待实抓校准**(沙箱代理拦截真实端点,无法验证响应结构/WAF 特征字符串是否与实际一致)。
"""
from __future__ import annotations

import json as json_module
import re
import threading
from datetime import datetime, timedelta, timezone

from marketdata.http import market_get, market_post, record_error
from marketdata.symbol import Symbol
from marketdata.types import NewsArticle
from marketdata.vendors.base import NewsVendor as _NewsVendorBase

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_CN_TZ = timezone(timedelta(hours=8))
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str | None) -> str:
    return _HTML_TAG_RE.sub("", text or "").strip()


def _parse_epoch_millis(ms) -> datetime:
    """毫秒时间戳(雪球 created_at)→ UTC datetime;解析失败回退 EPOCH。"""
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return _EPOCH


def _parse_datetime_str(s, fmt: str = "%Y-%m-%d %H:%M:%S") -> datetime:
    """"%Y-%m-%d %H:%M:%S" 格式时间字符串 → UTC datetime;解析失败依次回退到纯日期、
    再回退 EPOCH(照搬 news_collector.py 两级 try/except 的容错顺序)。"""
    text = str(s or "").strip()
    if not text:
        return _EPOCH
    try:
        return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        pass
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return _EPOCH


def _parse_cn_datetime_str(s, fmt: str = "%Y-%m-%d %H:%M:%S") -> datetime:
    """东财/公告接口返回的北京时间字符串 → aware UTC datetime。

    东财个股资讯的 date、公告的 notice_date 都是不带时区的北京时间；之前按
    UTC 解析会使消息时间晚 8 小时。纯日期按北京时间当日 00:00 处理；解析失败
    沿用原逻辑回退 EPOCH。
    """
    text = str(s or "").strip()
    if not text:
        return _EPOCH
    for candidate_fmt, candidate in ((fmt, text), (fmt, text[:19])):
        try:
            local = datetime.strptime(candidate, candidate_fmt)
            return local.replace(tzinfo=_CN_TZ).astimezone(timezone.utc)
        except (ValueError, TypeError):
            continue
    try:
        local = datetime.strptime(text[:10], "%Y-%m-%d")
        return local.replace(tzinfo=_CN_TZ).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return _EPOCH


# ---------------------------------------------------------------------------
# xueqiu(雪球个股新闻)
# ---------------------------------------------------------------------------

_XUEQIU_URL = "https://xueqiu.com/statuses/stock_timeline.json"
_XUEQIU_HOST = "xueqiu.com"
_XUEQIU_WAF_MARKERS = ("<textarea", "_waf_", "aliyun_waf", "<html")
_XUEQIU_WAF_MSG = "雪球被阿里云 WAF 拦截,纯 HTTP 无法通过,与 cookie 无关"


def _xueqiu_symbol_id(code: str) -> str:
    """A股 6 位代码 → 雪球 symbol_id(SH/SZ + code);雪球接口不识别 BJ,原值透传
    (照搬 XueqiuNewsCollector._get_symbol_id 的 SH/SZ/BJ 判断规则)。"""
    if len(code) == 6 and code.isdigit():
        if code.startswith("920") or code.startswith(("83", "87", "88")):
            return code  # BJ:雪球不识别,保留原值
        prefix = "SH" if code.startswith(("5", "6")) or code.startswith("900") else "SZ"
        return f"{prefix}{code}"
    return code


def _xueqiu_importance(title: str) -> int:
    if any(k in title for k in ("重磅", "突发", "紧急", "重大", "独家")):
        return 2
    if any(k in title for k in ("快讯", "公告", "研报", "业绩")):
        return 1
    return 0


def _looks_like_waf(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker.lower() in lowered for marker in _XUEQIU_WAF_MARKERS)


class XueqiuNewsVendor(_NewsVendorBase):
    name = "xueqiu"
    supports_markets = {"CN"}

    def fetch(self, symbols: list[Symbol], config: dict) -> list[NewsArticle]:
        a_share = [s.code for s in symbols if len(s.code) == 6 and s.code.isdigit()]
        if not a_share:
            return []

        cookies = (config or {}).get("cookies") or ""
        headers = {
            "User-Agent": _UA,
            "Referer": "https://xueqiu.com/",
            "X-Requested-With": "XMLHttpRequest",
        }
        if cookies:
            headers["Cookie"] = cookies

        result: list[NewsArticle] = []
        for code in a_share:
            params = {
                "symbol_id": _xueqiu_symbol_id(code),
                "count": 15,
                "source": "自选股新闻",
                "page": 1,
            }
            text = market_get(
                _XUEQIU_URL,
                host_key=_XUEQIU_HOST,
                params=params,
                headers=headers,
                min_interval_s=0.2,
                timeout=8,
                retries=1,
                parse="text",
                symbol=code,
                log_label="雪球个股新闻",
            )
            if text is None:
                continue  # market_get 失败已 record_error

            if _looks_like_waf(text):
                record_error(_XUEQIU_WAF_MSG)
                continue

            try:
                data = json_module.loads(text)
            except (ValueError, TypeError):
                data = None
            if not isinstance(data, dict):
                record_error(_XUEQIU_WAF_MSG)
                continue

            items = data.get("list", []) or []
            for item in items:
                try:
                    article = _parse_xueqiu_item(item, code)
                    if article:
                        result.append(article)
                except Exception:
                    continue

        return result


def _parse_xueqiu_item(item: dict, code: str) -> NewsArticle | None:
    external_id = str(item.get("id", ""))
    if not external_id:
        return None

    title = item.get("title", "") or (item.get("description", "") or "")[:80]
    if not title:
        return None
    title = _strip_html(title)
    content = _strip_html(item.get("description", ""))

    publish_time = _parse_epoch_millis(item.get("created_at", 0))
    url = item.get("target", "") or f"https://xueqiu.com/{item.get('user_id', '')}/{external_id}"

    return NewsArticle(
        source="xueqiu",
        external_id=external_id,
        title=title,
        content=content[:300],
        publish_time=publish_time,
        symbols=[code],
        importance=_xueqiu_importance(title),
        url=url,
    )


# ---------------------------------------------------------------------------
# eastmoney_news(东财个股新闻搜索,search-api-web JSONP)
# ---------------------------------------------------------------------------

_EM_NEWS_URL = "https://search-api-web.eastmoney.com/search/jsonp"
_EM_NEWS_HOST = "search-api-web.eastmoney.com"
_EM_NEWS_HEADERS = {
    "User-Agent": _UA,
    "Referer": "https://so.eastmoney.com/",
    "Accept": "*/*",
}


def _eastmoney_news_importance(title: str) -> int:
    if any(k in title for k in ("重磅", "突发", "紧急", "重大", "独家")):
        return 2
    if any(k in title for k in ("快讯", "消息", "公告", "研报")):
        return 1
    return 0


def _build_search_params(keyword: str) -> dict:
    search_param = {
        "uid": "",
        "keyword": keyword,  # 用名称搜索效果远好于代码(照搬原逻辑)
        "type": ["cmsArticleWebOld"],
        "client": "web",
        "clientType": "web",
        "clientVersion": "curr",
        "param": {
            "cmsArticleWebOld": {
                "searchScope": "default",
                "sort": "default",
                "pageIndex": 1,
                "pageSize": 15,
                "preTag": "",
                "postTag": "",
            }
        },
    }
    return {"cb": "jQuery", "param": json_module.dumps(search_param, separators=(",", ":"))}


def _parse_jsonp(text: str) -> dict | None:
    """剥 JSONP 外壳:"jQuery({...})" -> {...}。非预期结构返回 None(不 raise)。"""
    stripped = (text or "").strip()
    if not (stripped.startswith("jQuery(") and stripped.endswith(")")):
        return None
    try:
        data = json_module.loads(stripped[len("jQuery("):-1])
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


class EastmoneyStockNewsVendor(_NewsVendorBase):
    name = "eastmoney_news"
    supports_markets = {"CN"}

    def fetch(self, symbols: list[Symbol], config: dict) -> list[NewsArticle]:
        if not symbols:
            return []
        names = (config or {}).get("symbol_names") or {}

        seen: set[str] = set()
        result: list[NewsArticle] = []
        for sym in symbols:
            code = sym.code
            keyword = names.get(code) or code  # 缺名 fallback 用代码搜索(照老逻辑)
            for article in self._search(keyword, code):
                if article.external_id in seen:
                    continue  # 同一新闻可能出现在多只股票搜索结果里,去重(照老逻辑)
                seen.add(article.external_id)
                result.append(article)
        return result

    @classmethod
    def fetch_by_keyword(cls, keyword: str) -> list[NewsArticle]:
        """按任意关键词(行业/主题词,如"新能源汽车")搜中文新闻,不需 symbol_names 映射。
        供 client.news_by_keyword 复用(照搬原 EastMoneyStockNewsCollector.fetch_by_keyword)。"""
        return cls()._search(keyword, keyword)

    def _search(self, keyword: str, symbol_tag: str) -> list[NewsArticle]:
        if not keyword:
            return []

        text = market_get(
            _EM_NEWS_URL,
            host_key=_EM_NEWS_HOST,
            params=_build_search_params(keyword),
            headers=_EM_NEWS_HEADERS,
            min_interval_s=0.2,
            timeout=8,
            retries=1,
            parse="text",
            verify=False,  # 对齐原 EastMoneyStockNewsCollector(verify_ssl=False)
            symbol=symbol_tag,
            log_label="东财个股新闻",
        )
        if text is None:
            return []

        data = _parse_jsonp(text)
        if not data or data.get("code") != 0:
            return []

        items = ((data.get("result") or {}).get("cmsArticleWebOld")) or []
        out: list[NewsArticle] = []
        for item in items:
            try:
                article = _parse_eastmoney_news_item(item, symbol_tag)
                if article:
                    out.append(article)
            except Exception:
                continue
        return out


def _parse_eastmoney_news_item(item: dict, symbol: str) -> NewsArticle | None:
    external_id = str(item.get("code", ""))
    if not external_id:
        return None

    title = item.get("title", "")
    if not title:
        return None
    title = _strip_html(title)
    content = _strip_html(item.get("content", ""))

    url = item.get("url", "") or f"https://finance.eastmoney.com/a/{external_id}.html"
    publish_time = _parse_cn_datetime_str(item.get("date", ""))

    return NewsArticle(
        source="eastmoney_news",
        external_id=external_id,
        title=title,
        content=content,
        publish_time=publish_time,
        symbols=[symbol] if symbol else [],
        importance=_eastmoney_news_importance(title),
        url=url,
    )


# ---------------------------------------------------------------------------
# eastmoney(东财公告,ann API)
# ---------------------------------------------------------------------------

_EM_ANN_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"
_EM_ANN_HOST = "np-anotice-stock.eastmoney.com"


def _ann_importance(title: str, column_names: list[str]) -> int:
    if any(k in title for k in ("重大", "业绩预告", "业绩快报", "年报", "半年报")):
        return 3
    if any(k in title for k in ("季报", "分红", "增持", "减持")):
        return 2
    if any("临时" in c for c in column_names):
        return 1
    return 0


class EastmoneyAnnNewsVendor(_NewsVendorBase):
    name = "eastmoney"
    supports_markets = {"CN"}

    def fetch(self, symbols: list[Symbol], config: dict) -> list[NewsArticle]:
        a_share = sorted({s.code for s in symbols if len(s.code) == 6 and s.code.isdigit()})
        if not a_share:
            return []

        params = {
            "sr": -1,
            "page_size": int((config or {}).get("page_size") or 50),
            "page_index": 1,
            "ann_type": "A",
            "stock_list": ",".join(a_share),
            "f_node": 0,
            "s_node": 0,
        }
        headers = {"User-Agent": _UA}

        data = market_get(
            _EM_ANN_URL,
            host_key=_EM_ANN_HOST,
            params=params,
            headers=headers,
            min_interval_s=0.2,
            timeout=10,
            retries=1,
            parse="json",
            verify=False,  # 对齐原 EastMoneyNewsCollector(verify_ssl=False,东财 ann 端点 SSL 关闭)
            log_label="东财公告",
        )
        if not data or not data.get("success"):
            return []

        items = ((data.get("data") or {}).get("list")) or []
        result: list[NewsArticle] = []
        for item in items:
            try:
                codes = item.get("codes", []) or []
                stock_codes = [c.get("stock_code", "") for c in codes if c.get("stock_code")]
                if not stock_codes:
                    stock_codes = a_share[:1]
                article = _parse_ann_item(item, stock_codes)
                if article:
                    result.append(article)
            except Exception:
                continue
        return result


def _parse_ann_item(item: dict, symbols: list[str]) -> NewsArticle | None:
    external_id = str(item.get("art_code", ""))
    if not external_id:
        return None

    title = item.get("title", "")
    if not title:
        return None

    publish_time = _parse_cn_datetime_str(item.get("notice_date", ""))

    columns = item.get("columns", []) or []
    column_names = [str(c.get("column_name") or "") for c in columns]
    importance = _ann_importance(title, column_names)

    symbol_for_url = symbols[0] if symbols else ""
    url = f"https://data.eastmoney.com/notices/detail/{symbol_for_url}/{external_id}.html"

    return NewsArticle(
        source="eastmoney",
        external_id=external_id,
        title=title,
        content="",  # 公告通常只有标题,内容需另外获取(照搬原逻辑)
        publish_time=publish_time,
        symbols=symbols,
        importance=importance,
        url=url,
    )


# ---------------------------------------------------------------------------
# cninfo(巨潮资讯,交易所指定信息披露平台)
# ---------------------------------------------------------------------------

_CNINFO_STOCKLIST_URL = "http://www.cninfo.com.cn/new/data/szse_stock.json"
_CNINFO_QUERY_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
_CNINFO_STATIC_BASE = "http://static.cninfo.com.cn/"
_CNINFO_HOST = "www.cninfo.com.cn"
_CNINFO_HEADERS = {
    "User-Agent": _UA,
    "Referer": "http://www.cninfo.com.cn/new/commonUrl?url=disclosure/list/notice",
    "X-Requested-With": "XMLHttpRequest",
    "Content-Type": "application/x-www-form-urlencoded",
}

# 代码 → orgId 全量映射。进程内缓存,股票表一天最多变一次,不值得每轮重拉。
_CNINFO_ORG_CACHE: dict[str, str] = {}
_CNINFO_ORG_LOCK = threading.Lock()


def _load_cninfo_org_map() -> dict[str, str]:
    """A 股代码 → 巨潮 orgId 映射(带进程内缓存)。

    **orgId 无法由代码推导**:实测 600519→gssh0600519、000670→gssz0000670 看似有规律,
    但 002594→gshk0001211、601318→9900002221、300308→9900022016 全是特例。传错 orgId
    查询会静默返回 0 条(不报错),所以只能从全量表取。该表覆盖沪深京全部 A 股。
    """
    with _CNINFO_ORG_LOCK:
        if _CNINFO_ORG_CACHE:
            return _CNINFO_ORG_CACHE

    data = market_get(
        _CNINFO_STOCKLIST_URL,
        host_key=_CNINFO_HOST,
        headers={"User-Agent": _UA},
        timeout=30,
        retries=1,
        parse="json",
        log_label="巨潮股票表",
    )
    fresh: dict[str, str] = {}
    if isinstance(data, dict):
        for item in data.get("stockList") or []:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "").strip()
            org = str(item.get("orgId") or "").strip()
            if code and org:
                fresh[code] = org

    with _CNINFO_ORG_LOCK:
        if fresh:
            _CNINFO_ORG_CACHE.update(fresh)
        return _CNINFO_ORG_CACHE


def _cninfo_importance(title: str) -> int:
    if any(k in title for k in ("重大", "业绩预告", "业绩快报", "年度报告", "半年度报告", "年报", "半年报")):
        return 3
    if any(k in title for k in ("季度报告", "季报", "分红", "增持", "减持", "回购", "停牌", "复牌", "退市")):
        return 2
    if any(k in title for k in ("担保", "关联交易", "股东大会", "续聘", "澄清")):
        return 1
    return 0


class CninfoAnnNewsVendor(_NewsVendorBase):
    """巨潮资讯公告。交易所指定的信息披露平台,是 A 股公告的权威源头
    (东财公告亦聚合自此),作为个股维度的第二公告源与东财互备。

    接口是 POST 表单,故走 market_post。股票代码需先查 orgId 全量表。"""

    name = "cninfo"
    supports_markets = {"CN"}

    def fetch(self, symbols: list[Symbol], config: dict) -> list[NewsArticle]:
        a_share = sorted({s.code for s in symbols if len(s.code) == 6 and s.code.isdigit()})
        if not a_share:
            return []

        org_map = _load_cninfo_org_map()
        pairs = [(code, org_map[code]) for code in a_share if org_map.get(code)]
        if not pairs:
            record_error("巨潮公告: 未取得 orgId 映射(股票表接口可能失败)")
            return []

        try:
            page_size = int((config or {}).get("page_size") or 50)
        except (TypeError, ValueError):
            page_size = 50
        page_size = max(1, min(page_size, 100))

        data = market_post(
            _CNINFO_QUERY_URL,
            host_key=_CNINFO_HOST,
            data={
                "pageNum": 1,
                "pageSize": page_size,
                # 实测 column 取 szse/sse 结果一致,沪深京通吃,无需按市场拆分
                "column": "szse",
                "tabName": "fulltext",
                "plate": "",
                # 批量形如 "000670,gssz0000670;600519,gssh0600519"
                "stock": ";".join(f"{code},{org}" for code, org in pairs),
                "searchkey": "",
                "secid": "",
                "category": "",
                "trade": "",
                # 留空 = 全时段按公告时间倒序(最新在前)。不在 vendor 里算"今天",
                # 真正的 since 过滤由 client.news() 统一做。
                "seDate": "",
                "sortName": "",
                "sortType": "",
                "isHLtitle": "true",
            },
            headers=_CNINFO_HEADERS,
            min_interval_s=0.2,
            timeout=15,
            retries=1,
            parse="json",
            log_label="巨潮公告",
        )
        if not isinstance(data, dict):
            return []

        out: list[NewsArticle] = []
        for item in data.get("announcements") or []:
            try:
                article = _parse_cninfo_item(item)
                if article:
                    out.append(article)
            except Exception:
                continue
        return out


def _parse_cninfo_item(item: dict) -> NewsArticle | None:
    external_id = str(item.get("announcementId") or "").strip()
    if not external_id:
        return None

    title = _strip_html(item.get("announcementTitle") or "")
    if not title:
        return None

    code = str(item.get("secCode") or "").strip()
    publish_time = _parse_epoch_millis(item.get("announcementTime"))

    adjunct = str(item.get("adjunctUrl") or "").strip()
    url = f"{_CNINFO_STATIC_BASE}{adjunct}" if adjunct else ""

    return NewsArticle(
        source="cninfo",
        external_id=external_id,
        title=title,
        content="",  # 公告正文是 PDF,不抓(与 eastmoney 公告同策略)
        publish_time=publish_time,
        symbols=[code] if code else [],
        importance=_cninfo_importance(title),
        url=url,
    )
