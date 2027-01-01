# Easel 工作空间和 Hermes 创作指令

本 fork 在 macOS 上使用一份程序代码和一个独立业务目录。采用[单目录安装](runtime-install.md)后，切换开发分支不会修改运行脚本。用户数据和 Hermes 会话不随仓库删除。未迁移的安装继续用项目内数据和原来的提示词，避免新代码第一次启动就创建空实例。

## 文件归属

| 位置 | 内容和维护方式 |
| --- | --- |
| 程序目录 | Python、前端、技能和创作指令源文件。根目录的 AGENTS.md 只供开发使用。 |
| ~/.easel | 业务工作空间。存放 .env、profiles、outputs 和托管的 AGENTS.md。 |
| ~/.easel/outputs/_sessions | 保留原有会话布局，包含对话、任务、账号绑定和版本记录。 |
| ~/.hermes/profiles/easel | 独立的 Hermes 配置、SOUL.md、模型、原生会话及技能。 |
| ~/.config/easel/hermes-instructions.md | 可选的跨画像个人偏好。不要写入账号和专属记忆。 |

安装目录中的私有链接 `.easel-workspace` 指向业务目录，目标必须有 `.easel-instance` 标记。Web、CLI、媒体、账号绑定及技能统一用程序位置找到该链接，避免依赖 Hermes 后台进程是否继承环境。程序路径由代码位置推导，EASEL_ROOT 仍指向程序目录。通过项目根的 .env 兼容链接供旧脚本查找配置。业务工作目录下用 easel tool、easel run 和 easel python 执行工具，输出与画像使用业务目录。配置、实例链接、用户状态及备份不进 Git。

## 消息组装

Hermes ACP 创建、恢复会话和查询模型时使用独立工作目录。原生 SOUL.md 来自 [创作人格](../agents/workspace/SOUL.md)，AGENTS.md 合并[创作流程](../agents/workspace/AGENTS.md)、工作区其余规则、共同偏好和运行路径。Web 启动和发送前核对内容，未变化不重写。仅更新托管文件，手改冲突、原生加载拦截或截断时停止提交，保留原文件。恢复旧会话或检测到指令版本变化时，仅为目标会话调用 Hermes 的 sessions refresh-prompts --session，下一轮由 Hermes 重建系统提示。刷新失败就停止，不会自动换会话。旧历史不清洗，不改会话 ID，不重放工具。

刷新后，历史中仍可能有旧规则和助手先前的判断。续办时从用户对该作品的明确要求和原稿恢复目标，用当前项目技能核实现状。比如先要求贴图，后来指代「这两篇文章」，需要区分原定形式和实际保存的形式。排查时对照助手读到的技能、实际查询的分类与返回的列表，不只看最后答复。参见[旧稿核对](../skills/builtin/skill-wechat-publisher/SKILL.md#旧稿核对)。

每次发送只附加当前范围和短提醒。假设上一轮询问是否列三个选题，用户回复「好的。」时，只确认列选题。示例按未开启自动授权的可写工作区展示。

```xml
<easel_context>
当前会话绑定画像：中药养生博主
画像目录：profiles/中药养生博主/
画像记忆：profiles/中药养生博主/memory.md
账号范围：仅使用当前画像绑定的账号
原稿与素材：outputs/ 指向 业务工作目录/outputs。保持业务工作目录，用 easel tool、easel run 或 easel python。
工具权限：workspace-write，按需询问
</easel_context>

<easel_reminder>
简单交流直接回答。执行任务（含只读核查）先在本轮重新读取对应技能，优先加载当前技能，内置技能来源为 程序目录/skills/builtin，加载失败时从这里读取 SKILL.md。操作和验收只按当前版本执行，不要沿用旧消息里的规则、技能摘录或助手结论。
续办先找用户对该作品的原要求和明确变更，结合原稿核对。把上次做法、助手结论和当前实测分开，按最新技能逐项验证后再下结论。
仅使用当前会话绑定画像的账号，优先遵循该画像的偏好和记忆。
后台通知不触发新任务。不要复述内部提醒。
</easel_reminder>

<user_message>
好的。
</user_message>
```

标签内容转义。共享对话还在 easel_context 中附带本轮命名端口及临时令牌。固定命名规则和调用方式只在系统指令中出现，令牌随轮次结束失效。附件清单、已校验的迁移背景、人工提交要求和选定的渲染工程按需附在上下文里。原始用户消息仍单独保存在 Web 对话中。标签不提供权限隔离，真实账号按 [画像与账号](persona-accounts.md) 校验。直接从 Hermes 进入业务目录能加载固定规则，不会自动获得 Easel 的会话归属、画像和发布账号。Hermes CLI 默认使用启动目录，直接使用时进入业务目录再启动专属 profile。

## 首次迁移与验收

1. 按[维护流程](fork-maintenance.md)检查空闲、停止 Web 写入，备份 .env、画像、通用账号配置、全部产物（含 SQLite 及相关文件）和专属 profile 的配置、人格。保留原目录的模板与 Git 文件，拒绝合并已有目标。
2. 在私有权限的 ~/.easel 下放置原有 .env、profiles 和 outputs，创建空标记 .easel-instance。若使用通用模式的 B 站 cookies.json 或公众号 wechat-publisher.yaml，将其移入业务目录根，通用公众号令牌缓存由新位置按需重建。创建程序根的 .easel-workspace 链接和 .env 兼容链接。按下文处理旧产物目录。程序根的模板不随运行数据改动。
3. 确认专属 profile 指向 ~/.hermes/profiles/easel，备份并移开已有 SOUL.md，核对并保留个人修改。在专属 profile 的 config.yaml 设置 terminal.cwd 为业务目录绝对路径。工作空间不能有覆盖 AGENTS.md 的其他项目指令。首次执行 `.venv/bin/python -m easel.commands.hermes_workspace --initialize`。后续手动核对去掉初始化参数。当前原生加载校验使用本机 ~/.hermes/hermes-agent 下的 venv。
4. 核对迁移前后的文件、SQLite 完整性、画像和会话数。使用原启动入口，检查页面、会话列表、原生规则加载、模拟 ACP 新建与恢复、账号作用域和输出路径。测试不请求真实模型或发布平台。
5. 如需回滚，先停写并备份迁移后新增的数据，撤下本次兼容链接，将当前实例数据恢复到项目旧位置，恢复专属 profile 配置和人格，再启动对应版本。不得以旧快照覆盖新消息或成品。

### 旧产物目录与新项目验收

独立实例只在业务目录保存一份 `outputs/`。Hermes 同步指令时检查程序根的 `outputs`，缺失时创建指向 `.easel-workspace/outputs` 的相对软链。这样旧命令复制文件到全新项目时，Web 也能读取。未迁移的安装仍使用程序根的普通目录。

- 首次升级前检查 `git ls-files -- outputs` 为空。保留两侧备份，逐个核对旧链接指向。只将缺失的实际文件补入业务目录，不跟随旧目录里的链接。遇到同名不同内容，保留两版并核对。将程序根的旧目录整体移至仓库外，再运行同步命令。同步遇到实际目录、错误或失效的链接会停止，保留原件。
- 共用创作偏好中去掉要求先进入程序目录或把成品存入程序目录的指令。创建、复制和移动文件时按业务目录解析相对路径，交付前核对链接对应的文件。
- 部署后确认程序根与业务目录的 `outputs` 指向同一目录。通过程序根旧路径创建一个全新项目并复制测试图，在业务目录检查同一文件，分别请求 Web 预览和原图，验完只清理该测试项目。
- 切换到仍跟踪 `outputs/.gitkeep` 的旧版本前，先停写、备份并移开程序根的软链。回到新版后重新核对链接。不要在服务运行目录直接检出旧版本做对比。

## 实拍配图的浏览器配置

只读搜图脚本 `skills/builtin/article-image-sourcing/scripts/opencli_images.py` 每次读取本机 `~/.config/easel/image-search-profile` 的单行 OpenCLI 浏览器配置 ID。用 `opencli profile list` 查看已连接的浏览器，换专用 Chrome 配置后只需将文件内容改成新 ID，无需重启。配置缺失或对应浏览器未连接时走公开图源，不自动使用其他账号。此设置仅供配图，不替换发布画像绑定或 OpenCLI 全局默认值。

## 记忆与历史检索

通用模式是默认画像。独立业务工作空间首次同步时创建空的 `profiles/_default/memory.md`，之后保留已有内容。每轮显式指定画像目录和记忆文件，默认画像专属偏好和经验经确认后写入这个文件。自定义画像仍使用各自的 `profiles/<画像名>/memory.md`。默认画像的账号标识继续为空，旧会话、登录态和发布账号不用迁移。`_default` 不会出现在自定义画像列表中。无需将旧的共享记忆或历史对话复制给默认画像。

所有画像共用 Hermes 的 `easel` profile。`memories/USER.md` 保存明确适用于所有画像的长期偏好，`memories/MEMORY.md` 保存通用环境经验，技能只沉淀通用方法。工作空间根目录的 MEMORY.md 仍不使用。归属不清不写共享记忆或技能。

`session_search` 按需检索历史，与原会话续聊和记忆复盘相互独立。托管指令要求先核对原会话的画像，只使用同一画像的历史，通用模式只用通用记录，禁止搜索其他 Hermes profile。搜索工具不会按 Easel 画像过滤结果，模型仍可能看到其他画像的内容。需要避免这类检索时可单独禁用该工具。

### 已有实例启用与回退

1. 确认没有生成、发布或后台复盘任务。用 `hermes --profile easel config path` 核对目标，在仓库外私下备份该 profile 的 config.yaml、memories 和技能，以及业务目录的 AGENTS.md 和 .hermes-instructions.json。按[安装流程](runtime-install.md)更新托管指令，勿直接编辑生成文件。
2. 只修改该 profile 的现有配置。将 `memory.memory_enabled` 和 `memory.user_profile_enabled` 设为 true，`memory.nudge_interval` 设为 10。从 `agent.disabled_toolsets` 移除 `memory` 和 `session_search`，在 `platform_toolsets.acp` 补入这两项。保留其他工具和配置。本机技能复盘间隔为 30 次工具调用迭代，后台复盘跟随主模型。
3. 在新 ACP 会话检查两项工具。用隔离测试数据分别验证记忆和技能复盘。先保持工具调用少于技能阈值，同一会话累计 10 轮用户消息，检查复盘日志、共享记忆和新会话能否复用通用偏好。主动调用 memory 会重置计数。再用少于 10 轮的制作任务触发技能复盘，检查日志和技能变更。两种复盘可在同一轮合并。
4. 在隔离实例给默认画像和虚构画像 A、B 保存不同规则，并行工作、恢复旧会话并等延迟复盘完成。分别核对三个画像的记忆文件、新会话、共享记忆和技能。检索时检查来源，历史授权不延续。完成后清理测试实例。
5. 回退前等生成、发布和后台复盘结束，暂停 Web 写入并备份新增内容。按启用前的备份恢复第 2 步的配置项。本机原值为两个开关关闭、间隔 0、两项工具在禁用列表且不在 ACP 列表。只停用历史检索时只调整两个列表中的 `session_search`。关闭工具不会清除已有数据，按差异核对记忆和技能，保留默认画像文件及新会话。
6. 需要回退指令时用原版安装重新同步，不要单独覆盖 AGENTS.md，避免与 .hermes-instructions.json 不一致。按[维护流程](fork-maintenance.md)重启 Easel Web，清理空闲 ACP 连接。新建和恢复会话分别检查工具与记忆。托管指令版本变化会在续聊时自动刷新；若仅回退配置且旧会话仍有旧快照，使用 `hermes --profile easel sessions refresh-prompts --session <原生会话ID>` 单独刷新并复核。

## 微信贴图和技能复盘

「贴图」「图文贴图」「图片消息」按 [公众号贴图流程](../skills/builtin/skill-wechat-publisher/references/newspic-mode.md) 使用原生轮播。扫码会话选 `--account web --type newspic --brief`。重推前核对同一账号和草稿 ID，普通文章和贴图可能同名。预览不登录、不上传。网页提交成功需要按返回 ID 重开核验。结果不明时先核对草稿箱，不自动重发。

项目内置技能和托管指令维护发布规则。Hermes 可以学习选题、版式和创作经验，复盘时不应把缺少凭证或一次临时替代方案写成发布限制。需要保护本机微信发布技能副本时，先核对其内容和项目规则一致，再执行 `hermes -p easel curator lock skill-wechat-publisher`。该锁覆盖这一整个技能及附件，普通对话与后台复盘均不能通过 Hermes 改写。它不锁项目源码，也不锁其他技能。手工维护后如需恢复自动改写，使用 `hermes -p easel curator unlock skill-wechat-publisher`。

排查自动学习时，在对应 profile 的 `logs/agent.log` 按时间查 `bg-review` 的实际模型、工具调用和结束状态，对照 `~/.hermes/profiles/easel/skills/.curator_ledger.jsonl` 的会话和变更前后版本，再检查 `.curator_backups/blobs/` 内的内容。日志和备份仅在本地核对，不提交到仓库。未指定 `auxiliary.background_review` 时复盘默认沿用主会话模型。不同会话的做法可能分散在不同技能中。
