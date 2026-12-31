---
name: skill-wechat-publisher
description: |
  微信公众号文章自动创作与发布工具。给定参考文章、文字或文档，自动搜索整理全网相关信息、生成图文并茂的公众号文章，并发布到微信公众号草稿箱。特别强调反 AI 检测写作。
  触发场景（沾边就用）：用户提到"公众号 / 微信文章 / 推文 / 公号 / 发文 / mp / 草稿箱 / 群发"，或要求把话题/文档/笔记写成公众号文章并发布到微信。
layer: publish
---

# 微信公众号文章自动创作与发布

从素材输入到公众号草稿箱的完整自动化流程：用户只需提供话题或参考资料，skill 完成搜索调研、撰写、配图、排版、AI 味自检、发布。

> **不要调用 `baoyu-post-to-wechat` skill。** 路由时同时看到两者，一律选本 skill（`wechat-publisher`），它带多账号 / 主题排版 / 反 AI 检测 gate。

## ⚠️ 环境依赖（部分可跑）

| 能力 | 状态 | 依赖 |
|------|------|------|
| 公众号发草稿（`publish.py` → **默认后台会话**） | ✅ 可跑 | 先扫码登录公众号后台（`skills/shared/scripts/weixin_mp_stats.py login`，或 Web 账号页「登录公众号后台」）。**免 app_id/app_secret、免 IP 白名单**，只创建草稿，不自动群发 |
| 公众号发草稿（`publish.py --official-api` → 官方 HTTP API，回退） | ✅ 可跑 | `wechat-publisher.yaml` 的 `app_id`/`app_secret` + 出口 IP 加进公众号 IP 白名单 |
| 反 AI 检测（`ai_score.py`） | ✅ 可跑 | 纯本地，无外部依赖 |
| MD→公众号排版（`html_converter.py`） | ✅ 可跑 | 纯本地 |
| 生成配图（`generate_image.py`） | ❌ 当前不可用 | 需图像 API key（OpenAI Images / Gemini 代理） |
| 多平台同步（`multi_publish.py`，阶段七） | ❌ 当前不可用 | 需浏览器 + Wechatsync Chrome 扩展 |

核心链路（写作→排版→反 AI 检测→发草稿）的 Markdown / HTML 入口默认复用已扫码的公众号后台会话，不要求 `wechat-publisher.yaml` 或 `app_id`/`app_secret`；仅显式选择 `--official-api` 时需要官方 API 凭证。实拍配图无需生图 key，多平台同步默认不启用。

## 账号与人格

YAML 示例提供 2 个账号配置：`main`（刷屏AI / 飞哥 / `refined-blue`，热情北京口语，面向 AI 产品）与 `tech`（蒜是哪根葱 / 葱哥 / `minimal-mono`，冷幽默技术直男，面向工程实践）。官方 API 模式按 `--account` 或 YAML 的 `default` 选择账号。后台会话模式的实际发布账号以当前扫码登录的公众号为准，`--account` 不会切换浏览器登录态；没有 YAML 时，可用 `--author` / `--theme` 指定署名和主题，并优先使用当前 Easel Profile 的语气。

**必须按当前账号的 voice 改写语气** —— 两个号写出明显风格差异，这本身就是反 AI 检测的关键（平台对每个号建历史文风基线）。

## 前置条件

先核对本轮工作目录。独立工作空间中保持业务目录不变，按运行时指定的绝对路径调用程序目录的 Python 和脚本。示例里的 `outputs/` 和 `profiles/` 一律相对业务目录。不要切到程序目录查原稿，那里可能有同名旧文件。未使用独立工作空间时才从 Easel 项目根目录运行。

### 先确定草稿类型

「图文贴图」「贴图」「图片消息」「多图轮播」都选 newspic。普通图文文章选 news。复用历史素材、改稿和重推时也按本次指定类型执行。先按画像核实账号，提交前比对预览的类型、标题、图片顺序与张数。类型不符或所需通道不可用时保留本地稿件，不得自动换类型、换号或重投。用户明确改成普通文章时才对贴图目录使用 `--type news`。

### 旧稿核对

重推、查稿或登录后继续时，逐稿按以下顺序核对，答复中分列三项依据。只读核查不上传、不改稿。

1. **用户要求**。先找出用户对该作品指定形式的原话和后续明确变更，再实际查看对应本地目录，读已有的 brief.md、卡片计划、images/ 和 article.md，核对标题、短描述、素材顺序和张数。看不到原话或原稿就说明缺哪项。续办时泛称「文章」不表示改版。不得用上次存稿的类型、回执或后台列表反推用户要求。证据仍不足时标为待确认。
2. **上次操作**。从历史命令和回执辨别实际保存的类型。草稿 ID 对得上只能说明找到了上次保存的稿件。正文嵌图可能是临时替代，不能据此认定用户要求普通文章。
3. **本轮实查**。核实画像绑定的公众号，实际打开目标分类。如原稿有轮播计划、曾用正文嵌图替代或类型有争议，分别打开「文章」和「贴图」，核实选中状态和列表加载范围。默认列表或另一分类的总数不能证明某稿存在或缺失。按草稿 ID 核对类型、标题、内容和素材，贴图还须重开核验原生轮播与张数。区分「同名但类型不同」「目标分类查全后未找到」「尚未核实」「已核实」。缺少目标分类的实查证据时不得宣称已到位或需要重推。

核对结果不自动授权提交、删除或覆盖。需要实际存稿时遵循预览和确认流程，保存结果不明时不要重交。

### 公众号后台会话（Markdown / HTML / 贴图）

登录二维码优先在 Web 账号页展示，该页会轮询最新图片。需要在对话里发码时，确认登录进程仍在等待扫码，把当前二维码复制到项目下带唯一时间戳或随机后缀的新文件，再发送该新路径；每次刷新都使用新文件名。对话图片是静态快照，后台重截不会更新这份副本，应明确提示失效后需要重新获取。每 5 秒重截只是采集当前页面，不代表微信每 5 秒更换二维码。

先检查已有登录态，不要因缺少 YAML 或官方 API 凭证而停止发布：

```bash
python3 skills/shared/scripts/weixin_mp_stats.py whoami
# 仅在确认未登录或会话过期时执行，也可在 Web 账号页扫码登录
python3 skills/shared/scripts/weixin_mp_stats.py login
```

`loggedIn: true` 时普通文章用 `--input` / `--html`，网页贴图用 `--account web --type newspic --brief`；检查报错时先排查具体异常，不把网络或浏览器错误当成缺少 API 凭证。会话模式无需创建 `wechat-publisher.yaml`、调用 `wechat_api.py` 验证 token 或配置 IP 白名单。

### 可选回退：官方 API（`--official-api`）

只有显式选择官方 API 发布时，才执行以下凭证配置与连接检查：

```bash
cp skills/builtin/skill-wechat-publisher/wechat-publisher.yaml.example skills/builtin/skill-wechat-publisher/wechat-publisher.yaml
# 编辑该文件，填写 app_id / app_secret / author / theme，并在公众号后台配置出口 IP 白名单
python3 skills/builtin/skill-wechat-publisher/scripts/wechat_api.py list-accounts
# 验证 API 连接，仅输出状态，不输出 token
(cd skills/builtin/skill-wechat-publisher/scripts && python3 -c "from wechat_api import get_access_token; get_access_token(); print('OK')")
```

官方 API 配置文件固定放 skill 根目录（`config.py::_find_unified_yaml()` 只查此处），所选账号必须有 `app_id` 和 `app_secret`。API 参数细节见 [references/api_reference.md](references/api_reference.md)，错误码见 [references/errors.md](references/errors.md)。这些要求不适用于默认的后台会话发布。

## 完整工作流程（7 阶段，第 7 为可选 opt-in）

### 阶段一：理解需求与收集素材
搞清用户要什么，同时采集**真人味原料**（具体人名/时间/金额/产品版本/踩过的坑 —— 反 AI 检测最重要原料）。识别目标账号（AI 产品→main，工程→tech），选定 `article_structure` + `opening_hook`。产出 `outputs/主题名/brief.md`。

### 阶段二：全网信息搜索与整理
既搜**权威层**（WebSearch：资讯/数据/案例/官方报告），也搜**真人层**（Reddit/HN/V2EX/即刻/X/小红书的原话作语料）。关键数据多源交叉。产出 `research.md`，每条标来源、分层。

### 阶段三：撰写骨架稿（第一轮）
按结构写初稿，**允许有 AI 味**（下一阶段专门人味化）。`article_structure` 8 种、`opening_hook` 7 种的完整选择规则与写法见 [references/article-structures.md](references/article-structures.md)。骨架稿阶段就主动**混用行内标色**（见 [references/inline-markup.md](references/inline-markup.md)）。避免"首先/其次""值得一提的是""随着…的发展"等 AI 套话。

### 阶段 3.5：人味化改写 pass（反 AI 检测核心）
独立 pass，不与阶段三混。对骨架稿逐段过 **9 条强制清单**（Burstiness / 句式多样性 / AI 高频词黑名单 / 开头破冰 / 人称立场 / 事实密度 / 标点多样性 / 结构不完美 / 按账号 voice 过滤）。每条阈值、完整禁用词表、改写示例**必须逐条对照** [references/anti-ai-checklist.md](references/anti-ai-checklist.md)。

### 阶段四：配图

正文找图、换图或涉及现实生活、新闻、产品的实拍图时，先读 `article-image-sourcing`，按各段需要的年代和场景选图，再进入排版。缺图处保留纯文本。用户只要排版时保留现有素材。

普通图文（news）单独设计封面，与正文配图分开。优先使用用户指定的独立封面，否则按文章主题和画像风格单独制作横图，建议 1200×510、约 2.35:1，存为项目顶层 `cover.jpg`。看图核验主体、文字、比例，再显式传 `--cover`。不要把第一张图卡当作文章封面。无独立图时省略 `--cover`，预检会在稿件旁生成本地标题卡，检查后再提交。重复正文图、宽度不足 800 或比例明显不符会报错。仅当用户明确要求复用正文图时才用 `--cover` 加 `--allow-body-cover`。图片消息（newspic）仍用第一张卡。

以下仅适用于需要生成插画或图卡的稿件（生图需外部 key）。

默认风格 `hand-drawn-blue`；有具体数字/对比→用 `infographic-*`，金句大字→用 `marker-*`；图内需一字不差的文字→改走**排版卡 typeset-card**（HTML/CSS → 无头 Chrome 2× 截图）。风格选择、共享视觉原则见 [references/image-styles-guide.md](references/image-styles-guide.md)；排版卡设计系统见 [references/typeset-card.md](references/typeset-card.md)。一篇 6-10 张，统一一种风格。生图入口 `scripts/generate_image.py`（需图像 API key），上传用 `scripts/image_handler.py upload`。

### 阶段五：格式转换与排版
```bash
python3 skills/builtin/skill-wechat-publisher/scripts/html_converter.py article.md --theme refined-blue -o article.html
python3 skills/builtin/skill-wechat-publisher/scripts/html_converter.py article.md --list-themes
```
主题一般由 `publish.py --account` 自动从 yaml 读。15 套主题的推荐表与视觉简介见 [references/themes.md](references/themes.md)，行内标色系统见 [references/inline-markup.md](references/inline-markup.md)。主题预览：`assets/theme-previews/index.html`。

### 阶段 5.5：AI 味自检 gate（publish.py 内置强制拦截）
`publish.py` 发草稿前自动调 `ai_score.check_ai_score()`，分数 ≥ 阈值（默认 45）直接拦住。阈值：<35 🟢PASS / 35-45 🟡WARN / ≥45 🔴FAIL。手动看细节报告：
```bash
python3 skills/builtin/skill-wechat-publisher/scripts/ai_score.py outputs/主题名/article.md --threshold 45
```
命中时按脚本列出的 AI 套话/高频词逐句**重写整个句式**（不只换词），重跑到通过。可选双保险：朱雀 / GPTZero 第三方检测。

### 阶段六：发布到草稿箱（默认走后台会话，不自动群发）
```bash
python3 skills/builtin/skill-wechat-publisher/scripts/publish.py --account main \
  --input outputs/主题名/article.md \
  --cover .../cover.jpg --title "标题" --digest "120 字以内摘要" --exec
```
**默认走公众号后台会话发布**（免 app_secret、免 IP 白名单）——前提是已扫码登录后台
（`skills/shared/scripts/weixin_mp_stats.py login`，或 Web 账号页「登录公众号后台」）；封面与正文内嵌图会自动传 mp CDN。
若后台未登录会报错提示先登录。加 `--official-api` 可回退到官方 HTTP API（需 app_secret + IP 白名单）。
先省略 `--exec` 预览账号、模式和输入；dry-run 只打印参数，不验证登录态、上传或建草稿，不能据此宣称发布成功。向用户展示标题/摘要并取得确认后再执行。成功后调用 `skill-publish-log` 记录草稿；再告知用户登录 mp.weixin.qq.com 查看/群发。

### 阶段七：多平台同步（可选，默认不启用，当前环境不可用）
一键同步到知乎/掘金/CSDN/头条（均存草稿）。基于 Wechatsync Chrome 扩展 + `@wechatsync/cli`，需浏览器。触发方式与失败处理见 [references/multi-platform-sync.md](references/multi-platform-sync.md)。

## 贴图模式（newspic，与文章模式并列）
把标题、card_count 和短描述写入 brief.md，图片按顺序放入同目录 images/，首张作封面。已有卡片直接复用。运行项目脚本预览，核对用户指定的账号时加 `--expect-nickname` 和公众号实际昵称。

```bash
python3 skills/builtin/skill-wechat-publisher/scripts/publish.py --account web --type newspic --brief outputs/主题名/brief.md
```

确认后原命令加 `--exec`。网页贴图应返回 `type=newspic`、`verified=true`、预期张数和草稿 ID。核验异常先查同一 ID，禁止重复提交。官方 API 路径另行核验。字段、通道及验收见 [references/newspic-mode.md](references/newspic-mode.md)。

## 文件组织约定
所有产物放当前工作空间的 `outputs/主题名/`。最终稿和封面在目录顶层，研究稿、调试 HTML、配图等中间文件放 `assets/`。不要把临时产物写到 Skill 根目录。

## 脚本说明

| 脚本 | 用途 |
|---|---|
| `publish.py` | 完整发布（一键，含 AI 味 gate），支持 `--type news\|newspic` |
| `generate_image.py` | 统一生图入口（需图像 API key） |
| `newspic_build.py` | 贴图拆卡器（brief.md → card_plan.json） |
| `wechat_api.py` | facade —— 重导出下述模块 + CLI |
| `config.py` | （内部）yaml + 配图风格加载 / `set_account` / `get_config` |
| `wechat_token.py` | （内部）`get_access_token`，本地缓存 |
| `api.py` | （内部）图片上传 / 草稿 / 发布 |
| `html_converter.py` | Markdown → 微信 HTML（多主题 + 行内标色） |
| `image_handler.py` | 图片下载 / 上传 / 替换 |
| `ai_score.py` | 反 AI 检测自检（`--mode news\|newspic`） |
| `multi_publish.py` | 多平台同步（阶段七，默认不启用，需浏览器） |

## Profile 感知
有 Easel Profile 时，用 Profile 的账号定位/受众/语气凝练覆盖账号 voice；无 Profile 时退到 yaml 内置 `main`/`tech` 双账号 voice。

## 注意事项
- 文章始终发**草稿箱**，不自动群发；后台会话发布到当前扫码账号，官方 API 模式才用 `--account` 选择发布账号。
- 默认 dry-run；没有用户对当前标题、摘要、账号和素材的明确确认，不得添加 `--exec`。
- Markdown、HTML 与贴图三条入口都会在上传前扫描密钥、内部地址和路径，命中时必须改稿，不得绕过。
- 两账号 voice/theme 差异是反 AI 检测策略的一部分，不要趋同。
- 错误码（40164 IP 白名单 / 40001 token / 48001 未授权等）见 [references/errors.md](references/errors.md)。
