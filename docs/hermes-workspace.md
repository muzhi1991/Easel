# Easel 工作空间和 Hermes 创作指令

本 fork 在 macOS 上使用一份程序代码和一个独立业务目录。切换版本仍会影响脚本，删除代码后需要重新安装才可运行。用户数据和 Hermes 会话不随仓库删除。未迁移的安装继续用项目内数据和原来的提示词，避免新代码第一次启动就创建空实例。

## 文件归属

| 位置 | 内容和维护方式 |
| --- | --- |
| 程序目录 | Python、前端、技能和创作指令源文件。根目录的 AGENTS.md 只供开发使用。 |
| ~/.easel | 业务工作空间。存放 .env、profiles、outputs 和托管的 AGENTS.md。 |
| ~/.easel/outputs/_sessions | 保留原有会话布局，包含对话、任务、账号绑定和版本记录。 |
| ~/.hermes/profiles/easel | 独立的 Hermes 配置、SOUL.md、模型、原生会话及技能。 |
| ~/.config/easel/hermes-instructions.md | 可选的跨画像个人偏好。不要写入账号和专属记忆。 |

安装目录中的私有链接 `.easel-workspace` 指向业务目录，目标必须有 `.easel-instance` 标记。Web、CLI、媒体、账号绑定及技能统一用程序位置找到该链接，避免依赖 Hermes 后台进程是否继承环境。程序路径由代码位置推导，EASEL_ROOT 仍指向程序目录。通过项目根的 .env 兼容链接供旧脚本查找配置。业务工作目录下用程序的 Python 和脚本绝对路径执行技能，输出与画像使用业务目录。配置、实例链接、用户状态及备份不进 Git。

## 消息组装

Hermes ACP 创建、恢复会话和查询模型时使用独立工作目录。原生 SOUL.md 来自 [创作人格](../agents/workspace/SOUL.md)，AGENTS.md 合并[创作流程](../agents/workspace/AGENTS.md)、工作区其余规则、共同偏好和运行路径。Web 启动和发送前核对内容，未变化不重写。仅更新托管文件，手改冲突、原生加载拦截或截断时停止提交，保留原文件。恢复旧会话或检测到指令版本变化时，仅为目标会话调用 Hermes 的 sessions refresh-prompts --session，下一轮由 Hermes 重建系统提示。刷新失败就停止，不会自动换会话。旧历史不清洗，不改会话 ID，不重放工具。

每次发送只附加当前范围和短提醒。假设上一轮询问是否列三个选题，用户回复「好的。」时，只确认列选题。示例按未开启自动授权的可写工作区展示。

```xml
<easel_context>
当前画像：中药养生博主
记忆范围：profiles/中药养生博主/memory.md
账号范围：仅使用中药养生博主绑定的账号
工具权限：workspace-write，按需询问
</easel_context>

<easel_reminder>
结合上文判断意图，简单交流直接回答，执行任务先查对应 SKILL。
仅使用本轮画像的账号和记忆。公开发布、付费和账号变更须明确授权。
后台通知不触发新任务。不要复述内部提醒。
</easel_reminder>

<user_message>
好的。
</user_message>
```

标签内容转义。共享对话还在 easel_context 中附带本轮命名端口及临时令牌。固定命名规则和调用方式只在系统指令中出现，令牌随轮次结束失效。附件清单、已校验的迁移背景、人工提交要求和选定的渲染工程按需附在上下文里。原始用户消息仍单独保存在 Web 对话中。标签不提供权限隔离，真实账号按 [画像与账号](persona-accounts.md) 校验。直接从 Hermes 进入业务目录能加载固定规则，不会自动获得 Easel 的会话归属、画像和发布账号。Hermes CLI 默认使用启动目录，直接使用时进入业务目录再启动专属 profile。

## 首次迁移与验收

1. 按[维护流程](fork-maintenance.md)检查空闲、停止 Web 写入，备份 .env、画像、通用账号配置、全部产物（含 SQLite 及相关文件）和专属 profile 的配置、人格。保留原目录的模板与 Git 文件，拒绝合并已有目标。
2. 在私有权限的 ~/.easel 下放置原有 .env、profiles 和 outputs，创建空标记 .easel-instance。若使用通用模式的 B 站 cookies.json 或公众号 wechat-publisher.yaml，将其移入业务目录根，通用公众号令牌缓存由新位置按需重建。创建程序根的 .easel-workspace 链接和 .env 兼容链接。旧产物中若引用绝对路径，保留指向相应迁移数据的兼容入口。程序根的模板不随运行数据改动。
3. 确认专属 profile 指向 ~/.hermes/profiles/easel，备份并移开已有 SOUL.md，核对并保留个人修改。在专属 profile 的 config.yaml 设置 terminal.cwd 为业务目录绝对路径。工作空间不能有覆盖 AGENTS.md 的其他项目指令。首次执行 `.venv/bin/python -m easel.commands.hermes_workspace --initialize`。后续手动核对去掉初始化参数。当前原生加载校验使用本机 ~/.hermes/hermes-agent 下的 venv。
4. 核对迁移前后的文件、SQLite 完整性、画像和会话数。使用原启动入口，检查页面、会话列表、原生规则加载、模拟 ACP 新建与恢复、账号作用域和输出路径。测试不请求真实模型或发布平台。
5. 如需回滚，先停写并备份迁移后新增的数据，撤下本次兼容链接，将当前实例数据恢复到项目旧位置，恢复专属 profile 配置和人格，再启动对应版本。不得以旧快照覆盖新消息或成品。

## 实拍配图的浏览器配置

只读搜图脚本 `skills/builtin/article-image-sourcing/scripts/opencli_images.py` 每次读取本机 `~/.config/easel/image-search-profile` 的单行 OpenCLI 浏览器配置 ID。用 `opencli profile list` 查看已连接的浏览器，换专用 Chrome 配置后只需将文件内容改成新 ID，无需重启。配置缺失或对应浏览器未连接时走公开图源，不自动使用其他账号。此设置仅供配图，不替换发布画像绑定或 OpenCLI 全局默认值。
