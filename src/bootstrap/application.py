"""PanWatch 的 ASGI 应用装配根。

这里是进程启动时唯一创建 :class:`fastapi.FastAPI` 实例的位置。它只连接
HTTP 中间件、认证依赖和各模块 router；具体业务规则仍由 ``modules`` 与
``platform`` 承担，避免把应用入口演变成新的通用业务层。
"""

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from src.modules.administration.api import (
    auth,
    channels,
    datasources,
    health,
    logs,
    mcp,
    pats,
    providers,
    settings,
)
from src.modules.administration.api.auth import get_current_user
from src.modules.administration.api.settings import get_app_version
from src.modules.assistant import api as assistant_api
from src.modules.assistant.task_runner import assistant_task_runner
from src.modules.automation.api import agents, operation_plans, suggestions, templates
from src.modules.market.api import (
    discovery,
    intraday_movements,
    klines,
    market,
    market_review,
    messages,
    news,
    price_alerts,
    quotes,
    sentiment,
    stocks,
    themes,
)
from src.modules.opportunity import api as opportunity_api
from src.modules.paper_trading.api import paper_trading
from src.modules.portfolio.api import accounts, dashboard, history, ingest, wealth
from src.modules.screener import api as screener_api
from src.platform.dataset import api as dataset_api
from src.modules.research.api import (
    context,
    evaluations,
    feedback,
    insights,
    recommendations,
)
from src.modules.strategy.api import factors, playbooks
from src.web.response import ResponseWrapperMiddleware

app = FastAPI(
    title="PanWatch API",
    version="0.1.0",
    redirect_slashes=False,  # 避免重定向丢失 Authorization header
)

app.add_middleware(ResponseWrapperMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# 最后添加 = 最外层：JS/CSS/JSON 统一压缩（3Mbps 带宽下首屏明显更快）
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)

# 认证路由（无需登录）
app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
# 市场指数（公共数据，无需登录）
app.include_router(market.router, prefix="/api/market", tags=["market"])

# 需要登录的路由
protected = [Depends(get_current_user)]
app.include_router(
    sentiment.router, prefix="/api/market", tags=["market"], dependencies=protected
)
app.include_router(
    stocks.router, prefix="/api/stocks", tags=["stocks"], dependencies=protected
)
app.include_router(
    quotes.router, prefix="/api/quotes", tags=["quotes"], dependencies=protected
)
app.include_router(
    themes.router, prefix="/api/themes", tags=["themes"], dependencies=protected
)
app.include_router(
    market_review.router,
    prefix="/api/market-review",
    tags=["market-review"],
    dependencies=protected,
)
app.include_router(
    intraday_movements.router,
    prefix="/api/intraday-movements",
    tags=["intraday-movements"],
    dependencies=protected,
)
app.include_router(
    messages.router, prefix="/api/messages", tags=["messages"], dependencies=protected
)
app.include_router(
    klines.router, prefix="/api/klines", tags=["klines"], dependencies=protected
)
app.include_router(
    insights.router, prefix="/api/insights", tags=["insights"], dependencies=protected
)
app.include_router(
    accounts.router, prefix="/api", tags=["accounts"], dependencies=protected
)
app.include_router(
    wealth.router, prefix="/api", tags=["wealth"], dependencies=protected
)
# 成交同步：按路由单独鉴权（登录 JWT 或 trade:write PAT），不能挂全局 protected
app.include_router(
    ingest.router, prefix="/api", tags=["portfolio-ingest"]
)
app.include_router(
    agents.router, prefix="/api/agents", tags=["agents"], dependencies=protected
)
app.include_router(
    providers.router,
    prefix="/api/providers",
    tags=["providers"],
    dependencies=protected,
)
app.include_router(
    channels.router, prefix="/api/channels", tags=["channels"], dependencies=protected
)
app.include_router(
    datasources.router,
    prefix="/api/datasources",
    tags=["datasources"],
    dependencies=protected,
)
app.include_router(
    settings.router, prefix="/api/settings", tags=["settings"], dependencies=protected
)
app.include_router(
    logs.router, prefix="/api/logs", tags=["logs"], dependencies=protected
)
app.include_router(
    history.router, prefix="/api", tags=["history"], dependencies=protected
)
app.include_router(
    context.router, prefix="/api", tags=["context"], dependencies=protected
)
app.include_router(
    evaluations.router,
    prefix="/api/evaluations",
    tags=["evaluations"],
    dependencies=protected,
)
app.include_router(
    news.router, prefix="/api/news", tags=["news"], dependencies=protected
)
app.include_router(
    suggestions.router,
    prefix="/api/suggestions",
    tags=["suggestions"],
    dependencies=protected,
)
app.include_router(
    operation_plans.router,
    prefix="/api/operation-plans",
    tags=["operation-plans"],
    dependencies=protected,
)
app.include_router(
    templates.router,
    prefix="/api/templates",
    tags=["templates"],
    dependencies=protected,
)
app.include_router(
    feedback.router,
    prefix="/api/feedback",
    tags=["feedback"],
    dependencies=protected,
)

app.include_router(
    discovery.router,
    prefix="/api/discovery",
    tags=["discovery"],
    dependencies=protected,
)
app.include_router(
    price_alerts.router,
    prefix="/api/price-alerts",
    tags=["price-alerts"],
    dependencies=protected,
)
app.include_router(
    recommendations.router,
    prefix="/api/recommendations",
    tags=["recommendations"],
    dependencies=protected,
)
app.include_router(
    dashboard.router,
    prefix="/api/dashboard",
    tags=["dashboard"],
    dependencies=protected,
)
app.include_router(
    factors.router,
    prefix="/api/factors",
    tags=["factors"],
    dependencies=protected,
)
app.include_router(
    playbooks.router,
    prefix="/api/strategy",
    tags=["strategy"],
    dependencies=protected,
)
app.include_router(
    health.router,
    prefix="/api/health",
    tags=["health"],
    dependencies=protected,
)
app.include_router(
    paper_trading.router,
    prefix="/api/paper-trading",
    tags=["paper-trading"],
    dependencies=protected,
)
app.include_router(
    assistant_api.router,
    prefix="/api/assistant",
    tags=["assistant"],
    dependencies=protected,
)
app.include_router(
    screener_api.router,
    prefix="/api/screener",
    tags=["screener"],
    dependencies=protected,
)
app.include_router(
    opportunity_api.router,
    prefix="/api/opportunity",
    tags=["opportunity"],
    dependencies=protected,
)
app.include_router(
    dataset_api.router,
    prefix="/api/dataset",
    tags=["dataset"],
    dependencies=protected,
)


app.router.on_startup.append(assistant_task_runner.recover_pending)
# PAT 管理(需登录):创建/列出/吊销 MCP 用的个人访问令牌
app.include_router(
    pats.router, prefix="/api/pats", tags=["pats"], dependencies=protected
)
# MCP Server:挂在顶层 /mcp(不在 /api/ 下,绕开响应包装中间件保证 JSON-RPC 原样),
# 自带 PAT 鉴权,不走登录 JWT
app.include_router(mcp.router, prefix="/mcp", tags=["mcp"])


@app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
@app.get(
    "/.well-known/oauth-protected-resource/{_resource_path:path}",
    include_in_schema=False,
)
def oauth_protected_resource_metadata(request: Request, _resource_path: str = ""):
    """RFC 9728 元数据:MCP 客户端握手前会探测此端点决定鉴权方式。

    PanWatch 用静态 PAT(无 OAuth server),返回 authorization_servers=[] +
    bearer_methods_supported=["header"],告诉客户端直接用 Authorization Bearer。
    即便不用 OAuth 此端点也必须存在,否则客户端拿到 404 会因 schema 不匹配报错。
    """
    base = str(request.base_url).rstrip("/")
    return {
        "resource": f"{base}/mcp",
        "authorization_servers": [],
        "bearer_methods_supported": ["header"],
    }


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/version")
async def version():
    """获取应用版本号（公开接口）"""
    return {"version": get_app_version()}
