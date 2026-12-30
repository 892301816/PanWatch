# PanWatch MCP 接入指南

PanWatch 提供一个只读的 MCP（Model Context Protocol）端点，供 Claude Desktop、Cherry Studio、Cline、Codex 等支持 MCP 的客户端调用持仓、行情、策略、选股和提醒数据。

## 1. 创建令牌

1. 登录 PanWatch → 设置 → 左侧「MCP 令牌」。
2. 填写用途（例如 `Cherry Studio`），权限选择 **MCP 只读**。
3. 点击「创建令牌」，立即复制只显示一次的 `pwmcp_...` 明文。
   - 界面创建默认有效期 90 天，到期后重新创建。
   - 「交易同步」scope 只能调用成交同步接口，不能访问 MCP。
   - 令牌可在同一页面查看使用情况并随时吊销。

## 2. 连接参数

| 项 | 值 |
| --- | --- |
| MCP 端点 | `http://47.95.38.38:8085/mcp`（或你自己的 PanWatch 地址 + `/mcp`） |
| 传输 | Streamable HTTP，单次 POST JSON-RPC 请求，JSON 响应 |
| 认证 | 请求头 `Authorization: Bearer pwmcp_你的令牌` |
| 默认协议版本 | `2024-11-05`（客户端可在 initialize 中协商） |

注意不要加 `/api` 前缀；MCP 挂在顶层 `/mcp`，避免被普通 API 的统一响应信封包装。服务端只实现 `initialize`、`ping`、`tools/list`、`tools/call` 和通知类消息，不支持旧式 SSE 长连接，也没有 OAuth 登录页。只支持本地 stdio 的客户端可通过 `mcp-remote` 等桥接器连接。

## 3. 客户端配置

支持远程 MCP 且允许自定义请求头的客户端，配置等价于：

```json
{
  "mcpServers": {
    "panwatch": {
      "type": "streamable-http",
      "url": "http://47.95.38.38:8085/mcp",
      "headers": {
        "Authorization": "Bearer pwmcp_你的令牌"
      }
    }
  }
}
```

不同客户端的字段可能是 `type: "http"`、`http_headers`，或在新建远程 MCP 的表单中填写 Header，请按客户端界面调整。

需要 stdio 桥接的客户端（例如部分 Claude Desktop 配置）可用：

```json
{
  "mcpServers": {
    "panwatch": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "http://47.95.38.38:8085/mcp",
        "--header",
        "Authorization: Bearer pwmcp_你的令牌"
      ]
    }
  }
}
```

## 4. 验证连接

```bash
curl -s http://47.95.38.38:8085/mcp \
  -H "Authorization: Bearer pwmcp_你的令牌" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

调用示例：

```bash
curl -s http://47.95.38.38:8085/mcp \
  -H "Authorization: Bearer pwmcp_你的令牌" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"check_sell_discipline","arguments":{"symbol":"603626","market":"CN"}}}'
```

## 5. 可用工具

MCP 自动纳入新助手工具注册表中的全部 `read` 工具，并保留 3 个旧版兼容工具，共 20 个：

**账户与行情**

- `get_portfolio`：实盘和模拟盘持仓
- `get_stock_quote`：单股实时行情
- `search_stocks`：按代码或名称搜索股票
- `get_market_status`：A 股/港股/美股交易状态
- `get_watchlist`：自选股列表
- `get_technical_analysis`：旧版技术面摘要（兼容）
- `get_stock_suggestions`：旧版股票建议/分析（兼容）

**研判与选股**

- `check_trade_strategy`：按用户启用的策略卡检查一只股票
- `check_sell_discipline`：检查冲高回落、炸板未封、个股掉队、跌破前低、板块退潮、高开低走六条 A 股撤退纪律
- `get_market_overview`：A 股三大指数、涨跌家数、涨跌停与成交额概览
- `find_research_candidates`：最新研究候选、评分与观察计划
- `get_hot_stocks`：热门股票（成交额/涨幅榜）
- `get_hot_boards`：热门板块
- `get_board_stocks`：板块成分股
- `get_kline_summary`：日 K 技术指标摘要
- `get_stock_fundamentals`：估值、盈利与成长摘要
- `get_capital_flow`：主力资金流向摘要
- `get_dragon_tiger`：龙虎榜
- `get_stock_news`：近 7 天相关新闻

**价格提醒**

- `get_price_alerts`：查询价格提醒规则

## 6. 权限与限制

- **只读**：`record_trade`、`create_price_alert`、`update_price_alert`、`delete_price_alert` 等写工具不会出现在 `tools/list`，调用也会被拒绝。写入账本、创建/修改价格提醒仍需在 PanWatch 里由用户确认。
- 每次工具调用写入审计日志（工具名、耗时、参数摘要、结果状态），日志保留约 30 天；令牌的最后使用时间/IP 可在设置里查看。
- 令牌等敏感信息只通过 Bearer Header 传递；公网使用建议套 HTTPS，不要把令牌写进公开仓库或共享配置。
- MCP 的协议实现只提供工具能力，不含 resources/prompts；客户端只实现 MCP 的一小部分时以 `tools/list` 返回为准。
