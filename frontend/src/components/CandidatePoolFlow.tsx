import ProcessFlow, { FlowRule, type FlowStep } from './ProcessFlow'

const steps: FlowStep[] = [
  {
    id: '1',
    name: '情绪温度',
    hint: '先定干不干',
    chips: ['≥60 打板', '40–60 半仓', '<40 空仓'],
    body: (
      <>
        <FlowRule label="≥ 60（高潮 / 发酵）" value="正常打板，候选池挑 75 分以上的票" />
        <FlowRule label="40–60（分歧）" value="只做「弱转强确认」里竞价高开的票，仓位减半" />
        <FlowRule label="< 40（退潮 / 冰点）" value="空仓，候选池只看不买" />
        <FlowRule label="温度本身" value="0–100 分，50 为中性基准；涨停/炸板/昨涨停溢价/晋级率等因子加减后截断" />
        <FlowRule label="关键红线" value="炸板率 >35%、1→2 晋级率 <15% 视为危险" />
      </>
    ),
  },
  {
    id: '2',
    name: '盘后选票',
    hint: '16:30 收盘刷新',
    chips: ['一进二 55', '二进三 50', '弱转强 ≤30 只'],
    body: (
      <>
        <FlowRule label="一进二" value="今日首板，连板评分 ≥55" />
        <FlowRule label="二进三" value="今日 2 板，连板评分 ≥50" />
        <FlowRule label="弱转强观察" value="昨日涨停、今日断板但收红 / 跌幅浅，取前 30 只" />
        <FlowRule label="数据来源" value="当日涨停池（东财为主，本地日K兜底）" />
        <FlowRule label="次日 9:25" value="自动附加竞价数据，生成「弱转强确认」列表" />
      </>
    ),
  },
  {
    id: '3',
    name: '9 因子打分',
    hint: '0–100 分',
    chips: ['基准 50', '首封 +10', '开板 −', '换手 10–25%'],
    body: (
      <>
        <FlowRule label="首封时间" value="≤10:00 +10 · 10:00–11:30 +6 · 11:30–14:00 0 · 14:00–14:30 −4 · >14:30 −8" />
        <FlowRule label="开板次数" value="0–1 次最佳；≥3 次分歧过大" />
        <FlowRule label="封单比" value="封单额 / 流通市值，>1% 算强" />
        <FlowRule label="换手率" value="10–25% 最佳；>45% 视为死亡换手" />
        <FlowRule label="量能" value="当日量 / 5 日均量，1.5–3 倍健康" />
        <FlowRule label="板块联动" value="同题材涨停家数" />
        <FlowRule label="身位" value="空间板 / 板块龙一 / 前排 / 后排" />
        <FlowRule label="异动距离" value="距监管异动剩余空间" />
        <FlowRule label="高位惩罚" value="高位缩量扣分、低位首板加分" />
      </>
    ),
  },
  {
    id: '4',
    name: '9:25 竞价',
    hint: '怎么干',
    chips: ['高开 2–5%', '弱转强确认 ≥2%'],
    body: (
      <>
        <FlowRule label="高开 2–5%" value="正常溢价，开盘看承接" />
        <FlowRule label="平开 / 低开 2% 内" value="分歧，等 9:35 前快速翻红放量（弱转强买点）" />
        <FlowRule label="昨日炸板 / 烂板 + 今日高开 ≥3%" value="弱转强经典信号" />
        <FlowRule label="弱转强确认" value="昨日断板 + 今日竞价高开 ≥2%，自动列出" />
        <FlowRule label="竞价数据" value="9:25 快照；漏抓时盘后用东财分时 / 腾讯逐笔补" />
      </>
    ),
  },
  {
    id: '5',
    name: '盘中留档',
    hint: '观察日',
    chips: ['每 10 分钟', 'AI 30 分钟', '可关闭'],
    body: (
      <>
        <FlowRule label="证据留档" value="观察日每 10 分钟存一轮行情与证据（可改为其他频率或关闭）" />
        <FlowRule label="AI 研判" value="默认每 30 分钟一次，可按组调整" />
        <FlowRule label="同身位对照" value="同题材、同板位的竞争者横向比较" />
        <FlowRule label="同题材较强" value="同题材今日上涨但未涨停的参考票" />
      </>
    ),
  },
  {
    id: '6',
    name: '关注与回填',
    hint: '16:35 结算',
    chips: ['次日涨跌', '是否连板', '胜率'],
    body: (
      <>
        <FlowRule label="关注" value="候选池点「关注」→ 加入理财关注列表，同时写跟踪表" />
        <FlowRule label="回填" value="16:35 自动回填次日涨跌幅、是否连板" />
        <FlowRule label="统计" value="按来源（一进二 / 二进三 / 弱转强）分组统计胜率与平均收益" />
      </>
    ),
  },
  {
    id: '7',
    name: '复盘',
    hint: '周末 / 按需',
    chips: ['回测校准', '全池模式对照', '策略验证'],
    body: (
      <>
        <FlowRule label="回测校准" value="看不同分数段的晋级率，校准阈值" />
        <FlowRule label="全池模式对照" value="基础池 / 首次分歧 / 同组胜出 / 回封 的结果对比" />
        <FlowRule label="策略验证" value="把候选池条件交给策略中心回测，看真实收益" />
      </>
    ),
  },
]

export default function CandidatePoolFlow() {
  return (
    <ProcessFlow
      title="候选池流程"
      note="阈值与因子取自当前代码"
      steps={steps}
      accentSteps={['1', '4']}
    />
  )
}
