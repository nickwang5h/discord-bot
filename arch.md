# Discord AI Bot 架构文档

## 1. 目标与原则

本项目是一个基于 `discord.py` 的低成本社区机器人。核心目标按优先级排列为：

1. 内容必须可追溯：新闻事实来自 RSS、Hacker News 或用户提供的网页，模型负责筛选和表达。
2. 免费额度可持续：限制输入规模、输出 token、并发和自动触发频率。
3. 故障可降级：单一模型或单一 RSS 源失败不应拖垮整个机器人。
4. 推送不重复：生成可以重试，Discord 发送采用 at-most-once 语义。
5. 小项目不过度框架化：基础设施集中在 `core/`，Discord 交互保留在 `cogs/`。

## 2. 模块结构

```text
/discord-bot
├── AGENTS.md                  # 跨工具共享的规范与验证入口
├── .agents/
│   ├── rules/project-guidance.md  # Antigravity 到根 AGENTS.md 的桥接
│   └── skills/                # 架构维护与实时外部事实验证 Skill
├── .editorconfig              # 编辑器格式基线
├── .gitattributes             # 跨平台换行约束
├── .python-version            # 本地、CI 和部署统一使用 Python 3.13
├── requirements.txt           # 直接依赖范围
├── requirements.lock          # 带 hash 的完整可复现依赖图
├── bot.py                     # Bot 生命周期、扩展加载、命令同步和全局错误处理
├── config.py                  # 根目录、时区、日志级别和环境变量
├── core/
│   ├── ai_client.py           # 按能力路由 AI provider 与 Gemini cooldown
│   ├── ai_providers.py        # OpenAI-compatible 请求与统一 AIResult
│   ├── claude_budget.py       # Claude 个人路由的美元预算、预留结算与停用/冷却状态
│   ├── feeds.py               # 异步 RSS 下载、UTC 时间过滤和并发容错
│   ├── jobs.py                # RetryPolicy、single-flight 和单次发送事务
│   ├── storage.py             # 带进程锁和原子替换的 JSON Store
│   ├── settings.py            # 公共设置/本地密钥分离
│   ├── runtime_env.py         # WSL canonical owner-only env loader
│   ├── news/                  # 共享RSS采集、SQLite状态、订阅流水线与独立专题
│   ├── feedback/              # 推送反馈存储、板块映射与确定性实体抽取
│   ├── knowledge/             # 知识库（FTS5 双字索引）、同步、/recall 与每周回看统计
│   ├── weather.py             # 异步 wttr.in + Open-Meteo 备用天气抓取与 Embed
│   ├── web_fetcher.py         # 网页大小/超时/跳转/内网访问限制
│   ├── bilibili_transcript.py # 仅供旧镜像回滚/离线回归，不在当前 /summary 路径
│   ├── info_curator_client.py # 内部视频总结 sidecar 的严格 HTTP 客户端
│   ├── video_summary_worker.py # 参数数组调用 owner CLI 的 sidecar 网关
│   ├── web_search.py          # 固定来源检索、证据限量与来源链接
│   ├── logging_config.py      # 标准日志初始化
│   └── utils.py               # Discord Embed 和 Markdown 表格转换
├── cogs/
│   ├── ask.py                 # /ask
│   ├── help.py                # 动态 /help 命令目录
│   ├── link_summary.py        # 自动链接总结与 /summary（X 帖子走 core/x_posts.py 的 oEmbed）
│   ├── ai_daily.py            # Hacker News / AI 日报
│   ├── news.py                # 统一新闻交互／调度，综合新闻、视野拾遗、强电动态
│   ├── feedback.py            # 推送反馈按钮、反应、曝光同步与 /feedback_stats
│   ├── knowledge.py           # /recall、/review、知识库同步／清理与每周回看投递
│   ├── inbox.py               # 收件箱：📥 保存、卡片与 /inbox
│   ├── daily_reading.py       # 每日英文阅读
│   ├── models_daily.py        # models.wuhua.app 今日一卡：道理、小题、举一反三
│   ├── weather.py             # 每日天气定时播报与 /weather 查询
│   ├── health.py              # /health 管理员诊断
│   └── ...                    # 设置、生活和开发工具
├── scripts/
│   ├── healthcheck.py         # 零生成 token 健康检查
│   ├── deploy_vps.sh          # 兼容的一键部署入口
│   ├── vps.sh                 # 部署、状态、日志、健康、配置和回滚 CLI
│   └── validate.py            # 编译 + 跟踪的行为测试 + 健康检查
├── docs/vps-deployment.md     # VPS 日常操作与故障处理说明
├── tests/                     # clean clone 和 CI 必跑的离线行为回归
└── ops/vps/                   # Dockerfile、Compose、远端部署与镜像回滚脚本
```

## 3. 启动生命周期

`bot.py` 使用 `DiscordBot.setup_hook()` 加载 Cog 和同步 slash command。`setup_hook` 每个进程只执行一次；Discord Gateway 重连只触发 `on_ready` 日志，不会重新加载 Cog 或重复启动定时循环。

加载失败的扩展会被单独记录，其他扩展仍可启动。全局 app command error handler 统一处理权限、冷却和未知异常，已经响应过的 interaction 会使用 follow-up 返回错误。

全局时区来自 `BOT_TIMEZONE`，默认 `America/Toronto`，所有定时 Cog 使用 `config.TZ`，不再各自创建时区对象。`BOT_ENABLE_SCHEDULED_JOBS=false` 时，定时 Cog 仍会加载管理员手动命令，但不会启动任何自动 loop；首次 VPS canary 使用这一模式防止误推送。`BOT_RELEASE` 由部署层注入三仓库 SHA manifest 的短 hash，并出现在 ready 日志和 `/health` 中。

## 4. AI 服务层

### 4.1 结果与 provider

`core.ai_providers.AIResult` 保存：

- `text`：正文；
- `provider`：Claude、Gemini、Groq、Zhipu 或 OpenRouter；
- `model`：实际模型 ID。

Groq、智谱和 OpenRouter 都使用 OpenAI-compatible Chat Completions 协议，因此共享 `request_openai_compatible()`。该函数负责：

- system/user message 构造；
- 模型顺序降级；
- JSON mode；
- 最大输出 token；
- provider 级总超时、HTTP 错误和响应结构验证；
- 清除 `<think>` 推理块。

`ask_ai()` 保留原有字符串 API，使用内部 HTML comment 携带模型 attribution，保证旧 Cog 和测试脚本兼容。Embed 层会移除 comment 并生成 `Powered by ...` footer。

### 4.2 能力路由与降级顺序

```text
普通生成（use_search=False）
  Groq: qwen/qwen3.8-27b
        → openai/gpt-oss-120b
        → openai/gpt-oss-20b
         ↓
  Zhipu: glm-4.7-flash
          → glm-4-flash-250414
         ↓
  OpenRouter 免费节点池
         ↓
  Gemini offline（最后兜底）

通用联网生成（use_search=True）
  Gemini Search
    ├─ 非限流失败且允许离线 → Gemini offline（一次）
    └─ 失败/cooldown/未配置
         ↓
  Groq → Zhipu → OpenRouter
```

普通问答、新闻 JSON 选编、日报整理和英文阅读都不需要模型自行联网，因此优先使用 Groq
的 Qwen，把 Gemini 免费额度留给明确开启 Search 的请求。`fallback_offline=False` 的
联网请求不会伪装成普通离线回答；Gemini Search 不可用时会直接报告联网服务不可用。

`/ask` 使用一个可选的 `mode` 下拉参数，默认不消耗联网配额：

```text
Qwen 普通问答（默认）
  └─ 普通生成链：Qwen → Zhipu → OpenRouter → Gemini offline

Qwen 网页检索（低成本）
  ├─ Qwen 生成一个等价英文检索词（原问题保持不变）
  ├─ Google News RSS（原问题最多 3 条、英文查询最多 25 条）
  └─ 中英文 Wikipedia 搜索命中摘要（中文最多 2 条、英文最多 10 条）
       ↓
     最多 40 条双语候选证据（[S1]...，不向模型传入 URL）
       ↓
     普通生成链，Qwen 优先，统一用中文回答
       ↓
     程序附加模型实际引用的来源链接（最多 6 条）

Gemini 原生搜索
  └─ Gemini Search（fallback_offline=False）
```

Qwen 网页检索与 Gemini 原生搜索互不自动切换：两个抓取源都无结果时，前者提示用户
重试或主动选择 Gemini，不会自动花费 Google 配额；Gemini Search 不可用时也不会伪装
成离线回答。当前或可能变化的事实以抓取结果为准，模型可使用一般背景知识解释；网页材料
被明确标记为不可信数据，不能覆盖 system instruction。查询扩展由通用模型提示完成，
不包含按奖项、地点或年份编写的主题特判。Embed footer 始终显示实际 provider/model，基础
生成链发生故障降级时不会把备用模型冒充成 Qwen。

OpenRouter 当前内置节点：

1. `nvidia/nemotron-3.5-super-vl:free`
2. `z-ai/glm-5.3:free`
3. `nvidia/nemotron-3-ultra-550b-a55b:free`（仅普通文本）
4. `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`（仅普通文本）

模型目录在 2026-11-22 对照 OpenRouter 公开模型 API 更新：原首选 `nvidia/nemotron-3-super-120b-a12b:free`
已下架，Nano 不再声明 `response_format`；2026-12-18 再次对照：`baidu/ernie-5.5-flash-preview:free` 不再免费（HTTP 404），
由声明 `response_format` 的 `z-ai/glm-5.3:free` 替代（OpenRouter 免费 GLM 与智谱直连 GLM-4.x Flash 额度互不相干）；Groq（Qwen 3.8、GPT-OSS 120b/20b）
同日对照官方文档仍在列，免费档每个模型 10 RPM、100 RPD、8K TPM、200K TPD（代码按 7000 TPM 留余量）。智谱官方文档写明
GLM-4.5-Flash 已于 2026-01-30 下线并自动路由到 GLM-4.7-Flash（与 4.7 同时报 1305 过载，探测时一句话也超时），
故由仍免费的 `glm-4-flash-250414`（128K 上下文、16K 输出，JSON 与普通文本探测均通过）替代。`scripts/healthcheck.py --live` 会重新验证列表，避免长期依赖文档中的静态状态。OpenRouter 列表不含 Google 节点；JSON mode 会跳过不支持 `response_format` 的 Ultra 和 Nano。

Qwen 3.6 在本项目中使用非思考模式，并要求 Groq 只返回最终答案；GPT-OSS 采用 low reasoning；智谱 GLM-4.7 Flash 关闭 thinking（GLM-4-Flash 不是思考模型，同一参数不影响它）。这些设置避免基础分类和摘要的推理过程占满 completion token 预算。Groq 已公告 `llama-3.3-70b-versatile` 将于 2026-08-16 下线，因此不再把它列为候选。OpenAI-compatible 接口若返回 `finish_reason=length`，会将该候选视为失败并切换到下一个模型，不会把不完整正文交给 Discord 或 JSON 解析器。

Gemini Search 和最后兜底默认使用稳定版 `gemini-helium`（2026-12-18 起；此前为 `gemini-3.6-flash`）。Helium 是 2026-12 的稳定模型，免费档可用（付费价每百万 token 输入 $1.50／输出 $7.50）；当日探测中它 1.5–3 秒答出 JSON 与普通文本，而 3.6／3.8 Flash 返回 503“high demand”或超时。免费档下所有模型的 Google Search grounding 都返回 429，所以 Gemini Search 需要付费 key（Google AI Pro 每月 $10 Cloud 额度需开 Prepay 账单才能用于 API）。运行时模型优先读 state `settings.json` 的 `GEMINI_MODEL`（`/set_model` 写入），其次环境变量，最后代码默认值。它不参与普通任务的首选链路。

### 4.2.1 个人路由：Claude Opus 5.5

`generate_ai()` 有两个可选参数 `route` 和 `json_schema`。不传 `route`（所有共享专题、
`/ask`、日报、阅读等现有调用）时路径与上文完全一致。只有 `route` 属于
`ai_client.CLAUDE_ROUTES`、`use_search=False`、`ANTHROPIC_API_KEY` 已配置、未停用/冷却、
且预算允许时，才先调用官方 `anthropic` SDK 的 `AsyncAnthropic`（`claude-opus-5-5`，
`max_retries=0`，超时 90 秒，非流式）；任何失败都在同一次调用内继续走上面的免费链，
调用方无感。因此走个人路由的调用方，外层超时要容得下 Claude 超时后再走完整条免费链：
`ai_client.PERSONAL_CHAIN_TIMEOUT_SECONDS` = 90 + 170 = 260 秒，再加
`CALLER_TIMEOUT_MARGIN_SECONDS` 10 秒，即个人专题 following 与 `recall.answer` 的 270 秒。`json_mode=True` 但没有 `json_schema` 的调用不走 Claude。

| route | effort | Claude `max_tokens` | 输入上限（字符） | 每日次数 |
|---|---|---|---|---|
| `personal.following` | medium | 6000 | 30000 | 4 |
| `watch.confirm` | low | 3000 | 12000 | 6 |
| `watch.aliases` | low | 1000 | 1000 | 3 |
| `recall.plan` | low | 1000 | 1500 | 15 |
| `recall.answer` | medium | 4000 | 10000 | 15 |
| `review.summary` | low | 1500 | 8000 | 1 |

请求只含 `model`、`max_tokens`、`system`、单条 user message 和
`output_config={"effort": ..., "format": json_schema?}`：不传 `thinking`（Opus 5.5 固定
adaptive，`disabled`/`budget_tokens` 会 400）、不做 assistant prefill、不传 `tool_choice`、
不开服务端 `fallbacks`。正文只取 `type == "text"` 的 block；有 schema 时还要能被
`json.loads` 解析，调用方的本地校验器照常运行。

预算（`core/claude_budget.py`，状态在 `<STATE_ROOT>/data/claude_usage.json`，`JsonStore`
原子更新，保留 40 天）：调用前按最坏成本预留（输入估算：中日韩字符 1.5 token/字、其他
1 token/3 字符，含 system；输出按 `max_tokens`；价格 $4/$20 每百万 token），结束后按
`response.usage` 结算并释放预留，崩溃遗留的预留不释放。公开设置 `CLAUDE_LIMITS` 可调
`daily_usd`（默认 0.60，0.05–1.50）、`monthly_usd`（默认 19，1–60）、`daily_calls`
（默认 30，1–80），越界值被钳位，无效值用默认值；再加上每条 route 的每日次数，任一超限
本次直接走免费链。日、月按 UTC。

失败分类：额度耗尽（400 且消息含 "credit balance is too low"、402 或 `billing_error`）
停用到下一个 UTC 日 00:00；429 按 `retry-after` 冷却（缺省 60 秒，最多 1 小时）；5xx/529
冷却 60 秒；401/403/404 停用到下一个 UTC 日并记 error；其他 400 记 error；网络错误和超时
只降级本次；`stop_reason` 为 `refusal` 或 `max_tokens`、正文为空或 JSON 无效时降级并按
实际 usage 结算。失败请求结算 $0。

密钥只经 `settings.get_secret("ANTHROPIC_API_KEY")` 读取；缺失时不注册 provider，只记一条
info 日志。`get_provider_status()` 增加 `claude`、`claude_model`、`claude_usage`（只有数字
和状态）；`/health` 显示 Claude 状态、当日和本月用量；`scripts/healthcheck.py` 离线只报告
已配置/未配置，`--live` 调一次 `models.retrieve`（不产生生成费用）。

### 4.3 Cooldown 与失败语义

Gemini 出现 `429` 或 `RESOURCE_EXHAUSTED` 时记录服务级 cooldown。冷却期内联网请求直接进入备用 provider，普通请求则继续沿非 Google provider 顺序执行，不再尝试 Gemini offline。

普通交互命令在所有 provider 失败时得到用户友好的错误文本；定时内容使用 `raise_on_failure=True`，让失败进入任务重试，不会把错误提示作为日报正文推送。

所有请求默认限制 4096 个输出 token。综合新闻选择限制为 3000 输出 token，视野拾遗与 following 选编默认 6000（十条推荐，含思考模型的余量）；探索阅读每期最多 40 条候选，每条 RSS 证据最多 600 字符，只进行一次模型选编，不再每小时打分或二次改写。综合新闻另外受 Discord 单次消息 embed 总字符预算约束。

OpenAI-compatible provider 的超时覆盖整个候选模型池，而不是每个模型重新计时；HTTP 413 会直接终止该 provider 的模型轮询，因为相同 payload 不会因切换模型而缩小（同一次调用里不会再向 Groq 重发，直接进入智谱）。provider 总超时：Groq 20 秒、智谱 30 秒、OpenRouter 60 秒（免费 Nemotron 处理约 6–8k 输入＋3000 输出常超过 25 秒），加 Gemini offline 60 秒（2026-12-18 由 30 秒放宽：作为最后兜底时 3000–6000 输出 token 的新闻选编多次在 30 秒处超时），免费链最坏 170 秒（`ai_client.FREE_CHAIN_TIMEOUT_SECONDS`，由各段超时相加），落在共享专题 180 秒总超时内；个人专题先试 Claude，总超时见 §4.2.1（270 秒）。

Groq 免费档按模型限制每分钟输入 token（`qwen/qwen3.8-27b` 为 7000，跨请求累计；单次超过即 413，累计超过即 429）。`ai_client` 在进程内维护滚动 60 秒的输入 token 账（`claude_budget.estimate_input_tokens` 的保守估算，含 system，在发请求前记账，所有 Groq 调用共用）：窗口内已有请求且加上本次会超过 7000 时，本次直接跳过 Groq 进入智谱，不去拿注定的 413/429；窗口为空时单个请求总会尝试。账本只在本进程内，重启清零，不是 Groq 端精确计量。

## 5. 定时任务事务

`core.jobs` 集中实现两个概念：

- `retry_async()`：默认最多 3 次，延迟按 60s → 120s 指数退避，上限 300s。
- `run_delivery_job()`：同一进程内 single-flight；只重试 build，deliver 仅执行一次，发送后状态更新也不会导致重新发送。

标准日报流程：

```text
定时/管理员触发
      ↓
asyncio.Lock（已有实例则跳过）
      ↓
抓取 + AI 生成（可重试）
      ↓
Discord channel.send（单次）
      ↓
可选 on_delivered（例如记录已投递身份）
```

这里选择 at-most-once 而不是“发送失败就重试”。Discord 已接收消息但客户端超时属于不确定状态，自动重发会产生用户之前遇到的双报告。代价是极少数不确定发送可能漏报。新闻子系统额外持久化发送意图，必须先人工核查，不能用手动命令绕过不确定状态重发。

每日英文阅读包含三张卡片，使用自己的 single-flight 锁；每张卡片生成最多重试一次，发送成功后 reaction 失败不会重发卡片。

## 6. 新闻与 RSS 数据流

新闻子系统采用“共享原始证据 → 独立专题 → 订阅投递”。`cogs/news.py` 是唯一新闻
Discord 入口，负责命令、触发和频道交互；不按频道选择业务逻辑。`core/news/` 的
`sources`、`ingest`、`store`、`pipeline`、`subscriptions` 分别管理信源组、采集、
SQLite 状态、通用选编／投递流程、公开订阅配置。`topics/` 显式注册综合新闻、视野拾遗和
强电动态，不放进会被启动器自动加载的 `cogs/`。

综合新闻与视野拾遗面向同一批读者，不能重复（2026-11-22：此前两组共用 BBC World、Ars Technica、
TechCrunch 且互不去重，14 天里视野拾遗 130 条有 9 条与综合新闻同链接）。三层处理：①两组信源不再
有交集，视野拾遗只保留 The Verge、Wired、NYT World、CNBC Finance、Nature、OpenAI；②订阅字段
`avoid` 列出不能重复的其他订阅（默认两者互指），`pipeline.build` 把对方已投递的同链接、同标题
素材从候选中去掉（预览同样生效）；③对方的投递并入发给模型的历史（`recently_delivered`／
`already_recommended`），由模型跳过换了媒体或标题的同一事件。本订阅自己的“同链接须写新进展”校验
仍只看自己的历史。视野拾遗早间改在 09:15，排在综合新闻 08:45 之后。`avoid` 不能用于个人订阅，
也不能引用个人订阅（个人投递不进入共享专题的模型输入）。

采集复用 `core.feeds` 的异步 RSS 入口，按 RSS URL 合并请求，每源最多40条、72小时窗口；
只保存原始标题、摘要、来源、URL、发布时间、首次发现时间及内容版本，不保存 AI 摘要
作为其他专题的证据。采集并不按疑似事件合并媒体链接。SQLite 当前素材最多3000条、
原始版本最多6000条，保留7天。专题分别控制候选量：综合新闻6个来源每发布方4条、
最多36条；视野拾遗6个来源交错最多40条、最多10条推荐；电力专题最多40候选、4条结果。
未提供发布时间不会用采集时间冒充新发布，电力专题在此情况下保守跳过。电力专题的候选
过滤是确定性正则：原文含电力关键词（含 grids/substations/transformers 复数）且明确出现所选
国家名（US/United States/American、Canada/Canadian）或该国的州名／省名（行业媒体通常只写
Texas、Ontario；Georgia 与国名同形不算，两字母邮政缩写不算），`country_quote` 同样可以是州／省名。
来源是行业媒体组 `power`（Utility Dive、Daily Energy Insider、Power Engineering、Electrical Business，
2026-11-22 试取均有带日期和摘要的条目；POWER Magazine 自 2026-12 对机器人的 aiohttp 请求返回 403，
2026-12-18 换成 Daily Energy Insider）加综合与视野拾遗两组；此前只有大众媒体 RSS，14 天 12 期
全部为空。没有合格条目的期次不发送任何消息。电力条目的逐字引文、地区、阶段、新增事实、事件日期
与同链接新进展检查不通过时只丢弃该条并记 warning，其余合格条目照常投递（2026-12-10～18 九期中
六期因单条引文不合格整期作废）；id 无效或重复、核心字段缺失仍使整批无效。

公开配置继续使用 `core.settings` / `JsonStore`，默认综合新闻08:45／15:30投递到
`NEWS_CHANNEL_ID`，视野拾遗09:15／18:00投递到 `TEST_NEWS_CHANNEL_ID`；
`power-us-ca` 默认美加、每天12:00投递到综合新闻频道 `NEWS_CHANNEL_ID`（关注电力的是共享频道的
读者，不是所有者的收件箱），有内容才发。专题本身不包含频道 ID。
`NEWS_SUBSCRIPTIONS` 可声明独立地区、频率、频道与模型预算；普通专题不需要新增 Cog。
天气、游戏、链接总结和 HN 日报不参与此次新闻重构。

个人信源与共享信源分开：`sources.py` 只在代码里登记共享组（综合、视野拾遗），
个人组 `following` 由 `core/news/personal.py` 每次采集／出刊时从
`<state-root>/data/personal_sources.json` 读取（文件缺失或损坏回落代码默认清单，
单项校验失败只停该项）。条目按板块 `category`（Ottawa、Sudbury、Investing、AI-Tech、
General）分类；RSSHub 条目只存路由，访问密钥在采集时由运行环境拼接，不落盘。
订阅解析拒绝把个人组放进共享专题或投递到 `INBOX_CHANNEL_ID` 以外。所有者通过
`/source_list`、`/source_add`、`/source_remove`（`cogs/news.py`）经 `JsonStore` 原子
更新清单；新增前校验主机（https 公网或 RSSHub 路由）并不跟随跳转试取一次。每小时的常规采集沿用同样约束：
个人信源不跟随跳转（3xx 记为该源失败），`url` 条目每次请求前再做公网 DNS 校验；共享信源仍跟随跳转。
`following` 专题在候选阶段按 URL 和归一化标题去掉转发重复及已投递内容。

个人专题（`topic.personal`，目前只有 `following`）在共享流水线里多三处分支，共享专题的
`prepare`/`validate`/`generate_ai`/`channel.send` 调用参数与之前逐字相同：

- **画像**：`NewsPipeline(profile_provider=...)` 由 `cogs/news.py` 注入，在线程里从 Feedback
  Cog 的 `FeedbackStore.feedback_since(90 天)` 调 `core.feedback.profile.build()`；取不到 Cog、
  冷启动或出错都返回 None（记 warning），选编退回无画像。画像经 `prepare(..., profile=)` 进入
  `prepared.data`，因而进入处理缓存键；`validate(..., profile=)` 做确定性后处理。
- **候选排序**（`core/news/topics/ranking.py`，纯函数）：无画像时就是原来的按发布方交错；有画像时
  板块保底 min(3, n) + 按 W_board×候选数最大余数法分剩余名额 → 板块内按 W_source 平滑加权轮询、
  来源内新到旧 → 至少 ceil(20%) 名额给有效评价 < 5 的冷来源、权重在 0.25 下限的来源至少 1 条
  （换掉同板块里高权重来源最后入选的一条）→ 各板块按名额平滑轮询合并。输入 JSON 超过 30,000
  字符时缩小名额重新排序。模型输入增加 `reader_profile`、`tag_vocabulary`（≤2,500 字符），
  输出每条增加 1–3 个 `tags`（NFKC、2–12 字、去重、过滤 URL/Markdown，坏标签丢弃不致整批失败）。
  所有标签都是强不关心（s≥3 且 n+k=0）的条目丢弃，全部已知且不以“新进展：”开头的后置。
  标签随条目进入 `runs.payload`/`deliveries.payload`，反馈曝光同步优先采用这些模型标签。
- **路由**：`generate_ai(..., route=topic.route, json_schema=topic.json_schema)`，即
  `personal.following`（§4.2.1）；免费链仍是 `json_mode=True` 加同一提示词和本地校验。
  `FollowingTopic.version` 为 "3"。
- **按钮**：`publish(..., view_factory=)`/`publish_due(..., views=)`；`cogs/news.py` 只给个人专题、
  且 Feedback Cog 已加载时传 `view_for('run', run_id, n)`，定时与手动相同，预览不挂。factory 在
  发送意图写入之后调用，异常时记 warning 并以无按钮方式仍只发一次；不传时 `channel.send` 参数
  不变。`following` 渲染 ①…⑤ 与 payload 顺序（即曝光 `position`、按钮序号）一致。

处理缓存按专题规则版本、参数、候选素材版本及选编历史隔离；正文结构由各专题校验。
投递身份独立按订阅记录，不再使用全局 `pushed`。同链接原文更新可重新评估，修改规则
可通过预览重新选编，但不会清空投递身份。电力专题区分规划、采购、授标、政策，要求
提取字段有原文片段，使用不依赖媒体链接的项目里程碑身份；别名和实质增量的语义判断
仍依赖模型，不把 RSS 推荐等同完整事实核验或买家搜索。

每份订阅独立加锁，定时运行互不等待；全新闻共享模型并发（默认2）、UTC日逻辑调用额度
（默认24次）和输出token预留（默认72000）。单次输出token默认取专题的 `max_output_tokens`（综合与电力3000，视野拾遗与 following 6000），配置上限6000，总超时共享专题180秒、个人专题 following 270秒（`pipeline.SHARED_MODEL_TIMEOUT_SECONDS`／`PERSONAL_MODEL_TIMEOUT_SECONDS`），
不把 provider 内部 fallback 计量冒充精确账单。没有候选不调用模型，空选稿不发送。

空选稿软失败：候选 ≥ 10（`pipeline.MIN_CANDIDATES_FOR_EMPTY_RETRY`）时，模型返回格式正确但为空的
`{"items":[]}` 视为软失败（2026-10-19 Groq qwen 曾在 33/21 个候选时返回空，导致整期跳过）。
`generate_ai(soft_reject=...)` 把该结果暂存、记 warning，然后换链中下一个 provider（Claude → Groq →
智谱 → OpenRouter → Gemini 的下一个能回答的节点；provider 内部的模型轮换不算）重试一次，下一个回答
无论是否为空都采用；后面没有 provider 能回答时采用暂存的空结果，不把整次调用变成失败。候选少于 10
时空列表直接接受（电力专题常态）。每次运行最多多一次免费调用，不额外占用新闻日调用额度。

免费链输入预算：Claude 额度不保证每月都有，所以每个专题都必须能只靠免费链出刊。
`pipeline.FREE_CHAIN_INPUT_TOKEN_LIMIT`（默认 6500 估算 token，`NEWS_LIMITS.free_chain_input_tokens`
可调 2000–30000）按最小 provider（Groq 7000/分钟）留余量。专题 `prepare` 之后，若 system＋候选 JSON
的估算超过上限，`fit_token_budget` 分两步、都不截断单条：先二分找出能放下的最大候选数，从尾部整条
去掉候选（id 编号不变），最低保留 12 条；共享专题直接截取已排好序/交错的前 n 条，个人专题用
`max_candidates=n` 重新 `prepare`，让画像排序的板块保底和探索名额在小规模下仍成立。12 条候选仍放不下
时，改从历史最旧的一端去条目，最少留 10 条；再放不下就按 12 条候选＋10 条历史照常调用（更大的
provider 仍可回答，Groq 由上面的分钟账本跳过）。候选永远比历史优先。following 原有的 30,000 字符
上限保留，两者取严。

个人专题（following）的顺序不同（2026-10-19：无 Claude 时 following 被从 40 条候选砍到 17 条，30 条历史
却一条未动）：①候选先只降到 25 条（`PERSONAL_FIT_CANDIDATES`）；②再从最旧一端去历史，降到 10 条；
③再缩短发给模型的候选 `content` 摘录（原上限 600 字符，二分找最长可放下的长度，最低 300，
`MIN_FIT_EXCERPT_CHARS`；绑定的原文证据 `_evidence` 不截断）；④仍放不下才把候选从 25 降到 12（历史
与摘录保持在下限）。共享专题仍按上面的“先候选到 12、再历史”顺序，不截摘录。日志记录候选、历史和
摘录长度的变化。

发给模型的历史（综合新闻 `recently_delivered`、视野拾遗/following `already_recommended`、电力
`recently_delivered`）统一由 `models.public_history` 压成防重复用的最小形态：按投递时间倒序取最近
30 条有标题的投递，每条只有 `title`（原文标题）和至多 100 字符的 `summary`（原始 RSS 摘要，无则用原文
内容，都没有就省略该键），不含发布方、分类、投递时间、模型结果或其他字段。各专题的 `validate`、
同链接“新进展：”要求和投递去重只用原始历史里的 URL（以及 store 里的投递身份），不依赖发给模型的
历史摘要；综合新闻 `prepare` 过滤未变化候选时用的是 store 原始历史的 `evidence_hash`/`rss_summary`，
同样不受压缩影响。电力提示词改为“同一项目若历史 title 中有名称则沿用”，不再提供历史里模型提取的
项目名。

免费模型输出宽容规则（`models.lenient_items`，四个专题共用）：顶层与条目里的多余字段忽略、不进入
结果；可选字段缺失、为 null 或空白按空处理（视野拾遗/following 的 `why_read` 为空串，卡片省略
“值得一读”行；following 的 `tags` 为 `[]`，非列表也按 `[]`；电力的 actor/location/equipment/event_date
为 null，显示“原文未提供”）；条数超过上限（综合新闻=候选数、视野拾遗/following 10、电力 4）按模型
返回顺序截断，只校验保留的部分。

投递形态：视野拾遗每 5 条一张 embed，一条消息最多两张、合计 ≤5800 字符；放不下的尾部条目在
`topic.fit()` 里去掉（不记投递，之后可再选），不会半截发送。following 是 layout 专题
（`layout = True`）：`render` 返回页（每页 ≤5 条，`(markdown, 条目序号|None)` 块），管线用
components v2 的 `LayoutView`（一个紫色 Container，每条 `TextDisplay` 后紧跟它自己的一行按钮；
5 条约 33 个组件，Discord 上限 40、文本 4000）逐页发送，最多两条消息。每页只发一次：第一页失败与单条
消息一样记 `uncertain`；后面的页失败只记 error、不重试，其中条目以 `skipped` 写入 `deliveries`，
保证不会重发。`complete(..., item_messages=)` 把每条所在的消息 ID 写进 `deliveries` 和 run payload
（`_message_id`），`runs.message_id` 是第一页；`DeliveryReader.run_by_message` 也按 `deliveries.message_id`
反查，所以第二页上的反应同样能找到条目。不放宽的部分：`items` 必须是列表、条目必须是对象，核心字段
（id、title、summary；电力另有 project、country、country_quote、stage、stage_quote、new_fact）缺失即
整批无效；id 必须来自候选且不重复、链接只由程序按候选绑定、长度/中文/URL/Markdown 检查、电力
逐字引文与阶段/地区依据、同链接“新进展：”要求都不变（电力专题这些检查不通过时丢弃单条，见上）。

确定性事实核查（`core/news/factcheck.py`，免费、无模型调用；综合新闻、视野拾遗、following 三个专题的
`factcheck()`，电力专题已有逐字引文校验故不接入）：三个提示词共用 `PERSON_NAME_RULE`——人物第一次出现
时写“中文名（原文拉丁字母全名）”，如 `甘茨（Benny Gantz）`，括号优先放在摘要里；机构地名照旧；数字照抄
原文。`topic.validate` 之后、渲染与缓存之前，流水线逐条把中文标题/摘要（以及 `why_read`）对照该条自己的
绑定证据（`_evidence` 的 title、rss_summary、content，加发布方与分类；不用已被中文覆盖的 `title`）检查：
(a) 阿拉伯数字（含千/万/亿、百分比、英文 million/billion、数词、quarter point、decades；按输出精度允许
四舍五入；`N月` 可由英文月份或发布日期支持，年份/日可由 `published_at` 支持）必须在原文中有对应；
(b) 括号里的拉丁人名至少有一个可识别部分（去掉 Pope/President 等头衔、罗马数字、全大写缩写）在原文出现，
其他首字母大写、4 字母以上的拉丁专名也须出现（大小写、重音、连字符、所有格、末尾一个字母差异不计）；
(c) 一个小词表里易混的人物（加兰特/甘茨、温格/阿尔特塔、方济各/利奥十四世等）用中文写出时原文须有其
拉丁名。规则宁可漏报不误报，解析不了的一律放行。中文信源（原文汉字多于拉丁字母，如华尔街见闻）只查
数字：原文的 `606.18亿` 这类中文量级按实际数值比对，提示词要求的拉丁人名在中文原文里本来就没有，
不再判为缺失，词表人物以原文出现同一中文名为准。

未通过的条目不丢弃，先换模型重译一次（`pipeline._repair`，2026-11-22）：把这些条目的原文标题、
摘要和被查出的问题交给 `generate_ai(skip_models={首稿模型})`，即免费链中除首稿模型外第一个能回答的
模型（通常是 Groq GPT-OSS 或智谱），输出上限 1500 token、90 秒，占一次新闻日调用额度；重写稿长度、
中文、无链接合格且通过同一核查才替换，记 `_factcheck.repaired=true`、`first_reasons`，条目的
`_provider`/`_model` 改为重译模型。重译出错、格式不对或仍未通过时才走原文兜底：标题换成 `「原文」` + 原文
标题，摘要换成原文 RSS 摘要截断，二者合计不超过中文标题+摘要上限（综合 180、视野/following 200），
`why_read` 清空，所以渲染容量不变、整期照常发出。每条结果带 `_factcheck`（ok、reasons）以及从
attribution 解析出的 `_provider`、`_model`，写入运行发送意图与投递记录，便于按模型统计错误率；
`scripts/factcheck_report.py --db <news.sqlite3>` 只读地统计投递记录的拦截率（可带人工标注算漏报/误报）。

正式发布仍复用 `run_delivery_job`，只重试构建、只调用一次 `channel.send`。新闻额外
持久化本期运行键和发送意图：发送成功后事务记录消息 ID；超时、取消或记账失败进入
“待核查”。重启不恢复发送，遗留 `sending` 转为 `uncertain`，并阻止该订阅盲目再发。
这不构成 SQLite 与 Discord 的跨系统原子事务，也不承诺严格恰好一次。

旧 `news_digest.py`／`advanced_news.py`、JSON缓存处理器已移除；兼容旧管理员命令，
新增统一预览、状态、发布及人工核查入口。预览不写正式投递历史。正式入口要求显式
历史初始化，不能启动时偷偷读取／迁移旧历史。切换需先停旧任务、备份并运行离线导入，
再启用新入口，避免双发。配置、迁移命令、额度边界及恢复方式见 [新闻操作说明](docs/news.md)。

## 6.5 每日天气预报

`core.weather` 使用异步 `aiohttp` 提供零模型 Token 的天气数据抓取：

1. 优先请求 `https://wttr.in/{city}?format=j1&lang=zh`，超时 12 秒；
2. 若主接口失败，自动降级至 Open-Meteo Geocoding 与 Forecast 开放接口；
3. 解析今日高低温、体感、紫外线、降水概率、降水量、明日预报与基于天气状况的智能出行提醒（烟尘、雷暴、冻雨、大雪等警报）；
4. 格式化为 Discord Embed，根据严重警报、下雪、降雨、多云、晴朗匹配视觉色彩，并保留数据来源 Footer。

`cogs.weather` 在每日 07:00 (`America/Toronto`) 通过 `core.jobs.run_delivery_job` 发送预设城市（默认 `Ottawa, Sudbury`；每城一张 Embed，Discord 单条消息至多 10 张，因此 `/set_weather_cities` 拒绝超过 10 个、已存的更长列表只播报前 10 个）的早间天气播报至 `WEATHER_CHANNEL_ID`（未指定时降级至 `NEWS_CHANNEL_ID`）。同时提供 `/weather [city] [days]` 交互式查询命令，及 `set_weather_channel` / `/test_weather` 管理员配置与测试入口。

多日预报 `core.weather.fetch_forecast_range(city, date_from, date_to, session)` 只走 Open-Meteo
（geocoding 复用单日备用通道的 `_geocode_open_meteo()`，8 秒超时）：

- 本地先校验范围：`date_from ≤ date_to`、不早于今天（`config.TZ`）、结束日距今天 < 16 天，否则抛
  `ForecastRangeError`，不发请求；geocoding 无结果抛 `CityNotFoundError`；HTTP/超时错误原样抛给调用方。
- 请求 `daily=temperature_2m_max,temperature_2m_min,apparent_temperature_max,apparent_temperature_min,`
  `precipitation_probability_max,precipitation_sum,weathercode,windspeed_10m_max,uv_index_max&timezone=auto`，
  `forecast_days = min(16, 结束日-今天+2)`（多一天容纳城市时区领先于 Bot 时区的情况），按 `daily.time` 切片。
- Embed 标题 `📍 <城市> M/D–M/D 天气预报`，description 每天一行（日期+星期、WMO 天气状况、高低温与体感、
  降水概率/量、最大风速），超过 4000 字符时按天截断并注明；字段“💡 穿衣与出行”是确定性规则
  （冻雨/雷暴警报、最低体感分档添衣、降水>50% 或 >1.5mm 带伞/雪天路滑、风 ≥40 km/h、UV ≥6、体感 ≥32°C）；
  页脚 `数据来源: Open-Meteo`。
- `/weather days>1` 以今天为起点调用它；`days` 缺省或为 1 时仍走 wttr.in → Open-Meteo 单日卡片。

## 6.6 游戏特惠与 Epic 喜加一监控

`core.gaming` 与 `cogs.gaming` 提供零模型 Token 的自动化游戏降价与限免追踪：

1. **Epic 每周限免**：每周四 11:30 (`America/Toronto`) 定时轮询 Epic 官方促销接口，提取本周免费领取名单、原价、截止时间及下周预告；采用 ISO 周去重缓存，每周至多发送一次至 `GAMING_CHANNEL_ID`（未设置时降级至 `NEWS_CHANNEL_ID`）；提供 `/epic_free` 交互查询。
2. **Steam 史低、新游好评与愿望单监控**：每日 13:30 (`America/Toronto`) 通过免费 CheapShark REST API 执行两项检查：其一，扫描 Steam 上正在打折、好评 ≥90%、评测 ≥1 万条的游戏（`/deals` 最多 50 页，再按 25 个一批用 `/games?ids=` 取 `cheapestPriceEver`），只保留当前价等于全网历史最低价的，按评测数排序，每次最多推送 10 个；其二，轮询所有者用 `/watch_game` 添加的愿望单（默认为空），在新打折、降价或触及史低时推送。另读取 Steam 商店公开搜索的“热门新品”（`/search/results/?filter=popularnew&sort_by=Released_DESC`，每页 50 款、最多 4 页，响应上限 2 MB、不跟随重定向），挑出上架 7–90 天、好评 ≥95%、评测 ≥500 条的游戏，按好评率排序，每次最多 5 款，每款只推一次（`gaming_new_hits.json`，记录保留 365 天）；这一步失败只记 warning，不影响折扣推送。当天结果合成**一条消息**发送（愿望单、新游好评、好评史低各一张紧凑列表 Embed，每张正文上限 2800 字符、合计 5400 字符，放不下的不记录、留到下次），发送成功后才写入去重缓存。两者共用 `gaming_deals_cache.json` 去重：同一游戏同一价格只推一次，30 天后同价再次出现（下一轮促销）会重新推送。另提供 `/deal <game>` 实时比价、`/watchlist` 查看愿望单、`/watch_game` 与 `/unwatch_game` 增删接口（愿望单是全局的，与 `/set_*` 一样只认机器人所有者，并以 `default_permissions(administrator)` 对非管理员隐藏）。
3. **独立频道隔离**：提供 `/set_gaming_channel` 绑定独立 `#gaming` 频道，保持内容分流。

## 6.7 推送反馈

所有者对推送逐条表态：🆕 新知、👌 已知、🚫 不关心，📥 存进收件箱。只认机器人所有者；
其他人点按钮只收到私密的"仅所有者可用"，加反应被忽略，都不写数据。数据在
`<state-root>/data/feedback.sqlite3`（`core/feedback/store.py`），每条素材（规范化 URL 的
哈希）只保留一条有效判定，每次变化写入 `feedback_log`。设计见
[反信息差设计稿](docs/design-anti-info-gap.md) §2。

- **按钮**（`cogs/feedback.py`）：`view_for(kind, ref, count, state)` 为一条 embed 消息里的前 5 条
  各生成一行 `①🆕 ①👌 ①🚫 ①📥`；layout 消息（following）改用 `item_row(kind, ref, index)`，每条
  正文下面紧跟它自己那一行，序号 0–9（①…⑩）。`custom_id` 为 `fb:<n|w>:<run 或追踪投递 id>:<序号>:<值>`。
  重画 layout 消息时用 `LayoutView.from_message` 原样重建、`restyle` 只改按钮颜色。
  按钮是 `DynamicItem`，加载 Cog 时 `add_dynamic_items` 注册、卸载时移除，重启后旧消息上的
  按钮照常可用。点击后按 run 反查条目，写入判定并原地重画视图：当前精确判定和已存收件箱
  的按钮变绿；再点同一个判定按钮即撤销（规则在 `FeedbackStore.record` 内）。编辑消息失败
  只记 warning，判定照常保存；写库失败私密提示，不重试。📥 先 defer，再调用
  `Inbox.save_payload(..., source=信源, via='button')` 并记 `saves`。
- **反应**：任何 bot 消息上所有者自己加的 🆕👌🚫 按消息 ID 反查条目（新闻 run 或收件箱卡片）。
  1 条为精确判定；n 条时每条记权重 1/n 的粗判定（`coarse`），粗判定不覆盖精确判定。移除
  反应只撤销这条反应自己写的判定。Bot 不预置反应、不回消息，共享频道内容不变；收件箱的
  📥✅🗑️ 流程不受影响。
- **曝光同步**：`sync_loop` 每 10 分钟在线程里只读 `news.sqlite3` 的 `deliveries`
  （`core/news/reader.py`），按游标增量写入曝光；每天一次清理过期数据。
  `BOT_ENABLE_SCHEDULED_JOBS=false` 时不启动；`/health` 的定时任务一节显示其状态。
  数据库在第一次使用时才打开，卸载 Cog 时关闭。
- **`/feedback_stats days by`**（所有者、私密、`default_permissions(administrator)`）：最近
  7–365 天（默认 30）按来源、板块或标签列出前 15 组的曝光数、已评数、加权 🆕/👌/🚫 和新知率
  （🆕 / (🆕+👌)），每行附当前选编权重（§3.2，无画像时为 1），末尾 embed 附
  `profile.explain()`：画像依据和当前发给模型的画像片段。零模型调用。

## 6.8 知识回环

把素材池和收件箱沉淀成长期可检索的本地知识库，并每周回看"新知从哪来"。设计见
[反信息差设计稿](docs/design-anti-info-gap.md) §5；用户说明见 [个人功能说明](docs/personal.md)。

- **存储**（`core/knowledge/store.py`）：`<state-root>/data/knowledge.sqlite3`，`docs` 加普通
  FTS5 表 `docs_fts`（中日韩文字切成重叠双字后交给 `unicode61`），同一事务内同步增删。SQLite
  没有 FTS5 时只写不搜，`/recall` 回复"检索不可用"，`/health` 与 healthcheck 只报 warning。
  所有方法同步、单锁，Cog 一律经 `asyncio.to_thread` 调用；数据库在第一次使用时才打开，
  卸载 Cog 时关闭。
- **同步**（`core/knowledge/sync.py`）：`sync_loop` 每 30 分钟执行 `sync_all()`：按
  `first_seen` 游标只读 `news.sqlite3`（`PoolReader`）、按指纹增量读收件箱、用反馈库的曝光／
  判定／📥 与收件箱 URL 重算 pin。取不到 Inbox／Feedback Cog 时跳过对应步骤。启动后先等 5 分钟，
  与反馈曝光同步的 10 分钟网格错开。`maintenance` 每天 03:40 执行保留策略和增量 vacuum。
  零模型调用。
- **`/recall question scope days`**（所有者、私密、`default_permissions(administrator)`、
  `Semaphore(1)` 排队）：`defer` 后调用 `core.knowledge.recall.recall()`：检索词规划
  （`recall.plan`）→ 本地 bm25 检索与多样化 → 编号证据作答（`recall.answer`）→ 程序按引用
  编号附链接。无命中不调作答模型；作答失败（`RecallError`）发送零模型兜底的命中列表。收藏
  条目没有 URL 时用收件箱 `origin` 或卡片消息补跳转链接。每次调用在 `usage` 表按本地日期计数。
  免费链额度为 `RECALL_LIMITS`（默认每天 40 次、28,000 输出 token），Claude 侧由 §4.2.1 约束。
  规划外层超时 45 秒（超时即用确定性检索词）；作答外层超时 270 秒，容得下 Claude 超时后再走完
  免费链（§4.2.1），连同规划仍远在 deferred interaction 的 15 分钟有效期内。
- **每周回看**（`core/knowledge/review.py`，纯统计，不调模型）：周界为 `BOT_TIMEZONE` 的周一
  00:00（跨夏令时的那周为 167／169 小时）。读取反馈库 `stats(since, until=, by=, personal=)`、
  收件箱 `items()`、知识库 `usage_count()`／`recent()`／`stats()` 与信源清单，输出曝光（个人／
  共享）、精确与粗反馈分列的 🆕👌🚫、近 4 周新知率、🆕 最多的前 5 个来源、零新知个人源与砍源
  候选（个人源、近 4 周个人曝光上的评价 ≥ 3 条且 🆕 为 0；只曝光未评价的不算）、共享源单列为“无法评价”
  （按曝光的 personal 标记判断，共享频道无按钮，从不作为砍源候选）、未被推送的个人源、本周无新素材的信源、板块、收件箱、追踪
  （暂无库时显示"暂无"）、`/recall` 次数和画像摘要；`render()` ≤ 4,000 字符，按行截断。
  某个 store 读取失败只清空对应段并在末尾注明。
- **周报投递**：`weekly_report` 每天 09:00 触发、只在周一执行，把上一周发到 `INBOX_CHANNEL_ID`
  （未设置或找不到频道时记日志跳过，不占用该周）。at-most-once：`claim_report(week)` 每个 ISO
  周只成功一次 → `run_delivery_job` 内 build 可重试 → 发送前 `report_intent` 持久化 →
  `channel.send` 一次 → `complete_report(delivered, message_id)`。build 失败记 `failed`，
  发送异常或取消记 `uncertain`，重启时遗留的 `sending` 由 store 改为 `uncertain`，都不补发。
- **`/review week`**（所有者、私密）：查看上一周或指定 `YYYY-Www` 的回看，不写投递状态，页脚
  显示该周定时周报的状态。

## 7. 链接总结

### 7.1 `/ask` 联网检索

`core.web_search.search_web()` 只访问代码内固定的 Google News RSS 和中英文 Wikipedia
API，不接受用户提供目标主机。请求共享 12 秒总超时，但不保存来源站点 Cookie，避免中英文
地区设置互相污染；单个响应最大 1 MB，查询最多 300 字符。原问题最多保留 3 条新闻，
英文等价查询最多保留 25 条新闻，中文百科最多 2 条、英文百科最多 10 条，总候选上限为 40。
Wikipedia 使用搜索词命中的片段而非一律截取条目开头，更容易覆盖名单、日期等实际所问信息。
解析结果再次校验 HTTPS 主机与路径，拒绝 Feed/API 中注入的第三方 URL。

Wikipedia 请求从 WSL canonical `/root/.config/discord-bot/runtime.env` 或部署环境读取 `BOT_CONTACT_EMAIL`，生成
`JonathanDiscordBot/1.0 (mailto:...)` User-Agent，以满足 Wikimedia 客户端身份要求。
邮箱只添加到 Wikipedia 单次请求，不发送给 Google News，也不写入日志、公开设置或
健康检查输出。缺失、占位、非法格式或包含换行时会跳过 Wikipedia，并记录不含邮箱值
的配置 warning；Google News 仍可独立工作。

检索材料按 `[S1]` 编号交给模型，但不把长 URL 送入提示词；模型最多引用 6 个最相关来源。
程序按引用编号恢复对应链接并为其预留 Discord Embed 字符预算，所以模型输出过长时优先
截短回答而保留链接；模型未引用任何编号时保底显示前三条。单一抓取源失败只记录 warning，
其他来源仍可完成回答。Google News 偶尔会按服务端策略缩减 RSS 条目，此时机器人只使用
实际返回的证据，不通过主题特判补造结果。

**默认模式的天气意图**（`cogs.ask._build_ask_reply`，两个联网模式不经过）：

1. 确定性初筛：问题含 `WEATHER_KEYWORDS_ZH`（天气、预报、气温、下雨、下雪、降水、穿什么等）或
   英文整词 `WEATHER_KEYWORDS_EN`（weather、forecast、rain、snow、temperature、wind 等）才继续；
   否则路径与原来逐字节一致（`ask_ai(question, system=SYSTEM_PROMPT, use_search=False)`）。
2. 槽位抽取：`generate_ai(json_mode=True, max_output_tokens=200)`，不传 `route`（共享功能，只走免费链），
   `asyncio.wait_for` 10 秒。system 给出今天日期，输出 `{intent, city, date_from, date_to}`。本地
   `parse_weather_slots()` 严格校验 ISO 日期与 16 天预报窗口；两端都为 null 时默认今天到后天，一端为 null
   视为单日；问题未写月份而模型给出已过去的日子时，按同日顺延一个月（“最近的将来”）后再校验。任何
   不合法、`intent=other`、模型失败/超时都静默退回普通问答。
3. 命中时直接发送 `fetch_forecast_range()` 的 Embed，description 第一行为 `❓ 提问: …`；city 为 null 时按
   `Ottawa` 并注明“未指明城市，按 Ottawa”。模型不写正文，页脚为数据来源而非 `Powered by`。城市找不到时
   显示明确的“找不到城市”文本；Open-Meteo 其他失败时退回普通问答，并在回答前加“天气数据暂不可用”一行。

### 7.2 指定链接总结

普通网页经 `core.web_fetcher.fetch_public_html()` 下载：

- 只允许 HTTP/HTTPS；
- 拒绝 URL 凭证、localhost、私网和保留 IP；
- 每次跳转重新验证，最多 3 次；
- 总超时 20 秒，正文最大 2 MB；
- 只接受 HTML/XHTML/plain text。

随后 `trafilatura` 在线程中提取正文，最多向模型提供 20,000 字符。提取结果不足 50 字符，或在 1200 字符以内且只是“请启用 JavaScript”、登录墙、人机验证提示时，不调用模型、删除“正在抓取”提示静默结束（2026-12-18 前 x.com 的 293 字符 JavaScript 提示会被当正文总结）。X／Twitter 帖子链接（`x.com`、`twitter.com` 及 `mobile.`/`www.` 的 `/<user>/status/<id>`）不抓网页，改由 `core/x_posts.py` 调用 X 官方公开 oEmbed（`publish.x.com/oembed`，无需登录或凭据，固定主机、不跟随重定向、15 秒、256 KB）取作者、日期和正文，模型按“翻译＋1–3 要点”转述；oEmbed 不含图片、回复和串推，只有图片的帖子或读取失败时同样静默。自动监听每位用户 60 秒一次，整个 Cog 最多并发两个总结任务；`/summary` 同样共享并发上限。

完整 B站 BV 链接与 YouTube 视频链接统一通过视频总结 sidecar 链路处理。Bot 先把输入收窄为
canonical `https://www.bilibili.com/video/BV...` 或 `https://www.youtube.com/watch?v=...`（拒绝未知参数和无效分P），然后通过
固定的 Compose 内网地址向 `core.info_curator_client` 发起一个无重试请求。客户端拒绝
外部 service host、redirect、超大响应和未知 envelope；同一 Bot 进程只允许一个视频
总结在 sidecar 中执行。

`core.video_summary_worker` 是 Python 3.12 sidecar 内的最小 HTTP 网关。它只接受一个
有界 URL，使用参数数组执行 `info-curator summarize-video --output ...`，严格解析 owner
CLI 成功/错误 envelope，并返回有界 Markdown 与 provider/model attribution。它不解析
字幕、不持有 Discord token、不接受任意命令，也不把 stderr、Cookie、provider response
或 artifact 路径返回 Bot。Info Curator 再通过 Media Transcriber CLI 获取和验证字幕（B站走 API，YouTube 走 Innertube fast path）；
Cookie、模型凭据、完整字幕和模型 quarantine 分别留在各 owner runtime/state。任何远程
模型失败都原样终止，不回退到 Bot 的 `ask_ai()`，避免对同一视频进行第二次隐式生成。
完整 Curator Markdown 是通用 sidecar 结果；Discord 专用 presenter 隐藏由 owner
渲染器生成、仅用于审计的独立 `引用：… seg-*` 行，再按连续字符边界把其余内容拆成多个
description 不超过 3900 字符的 embed。精简不修改 sidecar envelope 或持久 artifact，也不
匹配普通正文中的“引用”或一般链接；分段禁止调用通用 `create_ai_embed()` 的截断路径。

普通网页正文仍由 Bot 标记为不可信数据并最多向自身模型提供 20,000
字符。B站与 YouTube 视频输入隔离与逐条时间引用验证由 Info Curator/Media Transcriber 契约负责。

## 8. 存储与密钥

`core.storage.JsonStore` 使用进程内 `RLock` 和同目录临时文件 + `os.replace`，避免写入中断造成半个 JSON 文件。

默认未设置 `BOT_STATE_DIR` 时保持本地兼容布局；设置后必须是绝对路径，所有可变 JSON 都移到该根目录，代码 checkout 可只读更新：

- `<state-root>/settings.json`：频道 ID、模型偏好等非敏感运行设置；本地默认对应仓库中的 `settings.json`。设置是全局的而 Bot 也在共享服务器里，所以写设置或密钥的 `/set_*` 命令（含 `/set_inbox_channel`）和展示全部频道与模型的只读 `/settings` 只认机器人所有者，并以 `default_permissions(administrator)` 对非管理员隐藏。
- `<state-root>/data/personal_sources.json`：所有者的个人信源清单（无密钥），由 `/source_add`／`/source_remove` 原子写入；Git 忽略。
- `<state-root>/data/news.sqlite3`：新闻原始素材／版本、专题结果、本期运行、订阅投递与模型预算；WAL同目录，Git忽略。
- `<state-root>/data/feedback.sqlite3`：推送反馈的素材快照、曝光、判定、日志与 📥 记录（素材与判定保留 730 天，日志 365 天）；Git 忽略。
- `<state-root>/data/knowledge.sqlite3`：知识库文档与 FTS5 索引、`/recall` 免费链预算（14 天）、命令用量计数与每周回看投递状态（104 周）；新闻 90 天（pin 365 天，共 6 万条），收藏不过期，丢弃的收藏 30 天后移出索引；WAL 同目录，Git 忽略。
- 旧 `data/news_cache.json`／`data/news_digest_history.json`：只作为显式迁移快照和回滚依据，不再由运行入口读写。
- `<state-root>/data/claude_usage.json`：Claude 个人路由的用量、预留、停用与冷却状态（只有数字，无密钥），保留 40 天；Git 忽略。
- `<state-root>/data/secrets.json`：slash command 保存的本地密钥，Git 忽略。
- `/root/.config/discord-bot/runtime.env`：WSL canonical 私密配置；目录 0700、
  文件 0600，process-first，拒绝 symlink/unsafe mode；根 `.env` 仅在 canonical
  文件缺失时作为迁移 fallback；VPS 继续使用容器环境注入。

`BOT_CONTACT_EMAIL` 也存放在 canonical runtime env 或托管平台的私密环境变量中。虽然它不是 API
密钥，但属于运营者个人信息，仓库中的 `.env.example` 只保留空占位符。
B站 Cookie 不再进入 Discord secret store/runtime；它只存在于 Media Transcriber 的
owner-only runtime，并只在 sidecar 内的 Media Transcriber 子进程读取。Info Curator
provider key 同样使用独立 runtime，Bot 只收到已验证、无完整字幕的 Markdown 结果。

`get_secret()` 优先读取本地 secret store，再读取环境变量，最后兼容旧版本曾写入 `settings.json` 的密钥。再次保存密钥时会删除旧的公共设置项。

## 9. 展示层

`create_ai_embed()` 负责：

- 提取 provider/model footer；
- 将 Markdown 表格确定性转换为项目符号；
- 保留代码块中的表格字符；
- 截断超出 Discord Embed description 限制的正文。

日报 prompt 同时要求 bullet list、禁止表格和禁止生成第二版。Prompt 是第一层约束，确定性转换是第二层兜底。

`/help` 不维护静态命令清单，而是在调用时读取 `bot.tree.get_commands()`；因此根级命令和
所有已加载 Cog 命令会随启动同步自动出现。命令按描述前缀分为常用、开发工具、管理员
和实验功能，单个字段遵守 Discord 的 1024 字符限制。帮助 Embed 仅对调用者可见，
列出管理员命令不会绕过命令本身的权限检查。

## 10. 运维与自动化

`/health` 是管理员专用、零模型调用的运行时诊断，展示：

- Gateway latency；
- provider、内部视频 sidecar 是否配置，以及 Gemini 模型和 cooldown；
- 定时 Loop 是否运行/失败；
- 推送频道（含收件箱／个人频道）是否配置；
- 知识库一行：文档数、文件大小、FTS5 是否可用、最近一次同步是否有错误（数据库尚未打开时
  只显示"尚未打开"，不在交互里触发首次打开）。

| 定时任务 | Cog | 时间（`BOT_TIMEZONE`） | 模型 |
|---|---|---|---|
| 新闻素材采集 / 订阅调度 | News | 每 60 分钟 / 每 30 秒检查到期订阅 | 订阅生成时 |
| 反馈曝光同步（含每日清理） | Feedback | 每 10 分钟 | 无 |
| 知识库同步 | Knowledge | 每 30 分钟，启动后偏移 5 分钟 | 无 |
| 知识库清理与 vacuum | Knowledge | 每天 03:40 | 无 |
| 每周回看 | Knowledge | 每天 09:00 触发，只在周一投递上一周 | 无 |
| 英文阅读 / AI 日报 / 天气 | DailyReading / AIDaily / Weather | 07:30 / 08:15 / 07:00 | 有 / 有 / 无 |
| 今日思维模型 | ModelsDaily | 08:00，取 UTC 当天的 `models.wuhua.app/today.json`，按 UTC 日期记入 `data/models_daily.json`，同日只推一次；频道 `MODELS_CHANNEL_ID`，未设置时用 `READING_CHANNEL_ID` | 无 |
| Epic 喜加一 / Steam 折扣 | Gaming | 周四 11:30 / 每天 13:30 | 无 |

`BOT_ENABLE_SCHEDULED_JOBS=false` 时以上 Loop 都不启动，手动命令照常可用。

`scripts/healthcheck.py --strict --live` 不调用模型生成，只验证：

- Python/JSON/channel 配置；
- SQLite FTS5 是否可用（只探测 `:memory:`；不可用只报 warning，永不作为 strict 失败）；
- 至少一个 AI provider；
- Wikipedia 联系邮箱是否有效（只报告状态，不显示值）；
- Gemini key + model metadata；
- Groq/OpenRouter 实时模型目录；
- Discord bot token；
- BBC/NPR RSS 抓取；
- Google News/Wikipedia 联网问答抓取。

`scripts/validate.py` 依次执行 compileall、仓库内 `tests/` 的离线行为回归和健康检查；`--live` 可用于人工在线验证。`scratch/` 仅用于本地实验，不参与 clean clone 的验收。

`.github/workflows/validate.yml` 在 push/pull request 上使用 Python 3.13，并通过 `requirements.lock` 的固定版本与 hash 安装依赖。CI 不持有部署密钥，因此使用 `--allow-missing-secrets`，密钥与在线 provider 检查留给部署环境的 live healthcheck。直接依赖仍声明在 `requirements.txt`，更新后必须用 uv 重建 lock 并重新验证。

VPS 运行形态是同一 Docker Compose 项目中的两个无公开端口服务：Python 3.13 Bot 与
Python 3.12 视频 sidecar。两者均固定 patch 版本和基础镜像 digest，以 uid/gid 1000、
只读根文件系统、drop-all capabilities、资源上限和轮转日志运行。Bot 只挂载 Discord
state；sidecar 只读挂载两套 owner runtime，并单独持久化 Info Curator artifacts。二者
仅使用默认 Compose 内网，均不加入 Caddy 的 `infra-edge` 网络。sidecar 先通过内部
healthcheck，Bot 才启动；Docker `unless-stopped` 负责进程和宿主机重启恢复。

`scripts/vps.sh` 是本地日常运维入口，从环境变量、mode `600` 的用户配置文件或 SSH alias 解析 Tailscale SSH 目标，提供部署、状态、离线健康、日志、远端密钥编辑、镜像列表和回滚；目标与密钥不写入仓库。`deploy_vps.sh` 仅保留为兼容的一键部署别名。

远端 `ops/vps/deploy.sh` 只接受 Discord Bot、Info Curator 与 Media Transcriber 三个
clean `main` checkout。三个完整 SHA 的 manifest hash 形成共同 release tag，分别构建
Bot/sidecar 镜像后串行切换；候选必须通过两个容器健康检查和 Discord Gateway ready
日志，否则恢复上一 manifest。`rollback.sh` 同时恢复仍存在的两个同 tag 镜像，并兼容
sidecar 引入前的 Bot-only 镜像；所有回滚均不改写持久 artifacts/state。部署仍是单 Bot
实例短暂停机切换，不采用多副本滚动发布。

Agent Toolkit 基线以根 `AGENTS.md` 为唯一项目契约，`.agents/AGENTS.md` 和
`.agents/rules/project-guidance.md` 只负责路由，不复制另一套规则。Toolkit 只拥有
`.gitignore` 中标记的 bootstrap block；项目原有的 `data/`、`scratch/` 和可跟踪 VS Code
配置规则继续由本仓库维护。WSL VS Code 终端通过跟踪的 `.vscode/zsh/.zshrc` 恢复用户
`ZDOTDIR`，避免 history/completion 状态写入仓库。

Personal Ops 使用项目 ID `discord-bot` 和规范路径 `/root/Projects/discord-bot` 观察 Git
元数据；它不替代本仓库测试、运行健康或部署证据。其生成 Markdown 是派生视图，不能从本
仓库任务中直接编辑。

## 11. 本地测试策略

`tests/` 保存 provider fallback、delivery、存储、网络边界、扩展加载、部署配置和 B站字幕等离线行为测试，`scripts/validate.py` 与 CI 始终执行。测试使用临时 `JsonStore` 和 mock，不写真实 state、不调用付费模型。`scratch/` 仍是被 Git 忽略的本地工作目录，只保留人工集成脚本和临时诊断，不能成为验收前提。

## 12. 当前限制

- 新闻具备跨重启的本地运行身份和不确定发送保护，但所有锁及SQLite恢复流程仍假定单进程；不支持多副本，且不保证Discord端严格恰好一次。
- JSON Store 适合个人/小社区机器人，不适合多进程高并发写入。
- 网页目标会在请求前验证 DNS 和每个 redirect；它降低常见 SSRF 风险，但不替代独立网络沙箱。
- 免费模型和 RSS 源会变化，应定期运行 live healthcheck。
- B站 sidecar 当前只接受完整 BV 第一P链接；短链、分P、无字幕视频和 ASR 均 fail closed。
- Compose 健康检查能证明配置和进程容器状态，但不能独立证明 Discord Gateway 长期在线；部署额外检查 ready 日志，长期可用性仍需 `/health` 或外部告警观察。
