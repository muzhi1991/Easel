# Easel Prompt Stack

> Easel Agent 的 prompt 由多层文件组合而成，与所选执行引擎解耦，每层职责明确、互不干扰。

## 组合顺序

```
Layer 1: SOUL.md         人格 + 能力总览（搭子语气、沟通风格、对五层能力的自我认知）
Layer 2: AGENTS.md       分工规则 + 编排逻辑 + Plan Mode + 制作层执行流程
Layer 3: 运行时说明       当前引擎、项目路径与权限（OpenClaw 同步时另生成 CONTEXT.md）
Layer 4: SKILL           被触发时加载 SKILL.md + 按需读取 references/ 下的文件
```

## Hermes 独立工作空间的职责分工

| 来源 | 职责 |
|---|---|
| Hermes 原生指令和后台复盘 | 判断是否需要保存或整理共享记忆，选择存储目标，执行记忆与技能复盘。频率和模型由 Hermes 配置控制。 |
| Easel 固定指令 | 约定哪些信息可跨画像共享、检索历史如何核对归属，以及业务授权边界。 |
| 画像管理技能 | 用户确认后，更新当前画像的专属文件。 |
| 每轮 `easel_context` | 传递本次会话实际绑定的画像、目录、记忆文件、账号范围及工具权限。 |
| 每轮 `easel_reminder` | 提醒遵循当前画像偏好和记忆、核对任务和技能，不重复记忆更新流程或授权条款。 |

Web 和 CLI 通过 `easel/persona.py` 的 `hermes_turn` 组装结构化消息，用户原文单独放在 `user_message`。实际账号由服务端绑定。使用旧消息前缀的入口仍由 `persona_prefix` 提供画像说明。

> **记忆作用域**：Easel 不使用工作区根目录的全局 `MEMORY.md` 承载账号知识。每个会话直接使用绑定画像的 `profiles/<当前画像>/memory.md`。在 [Hermes 独立工作空间](hermes-workspace.md#记忆与历史检索)中，通用模式是默认画像，使用 `profiles/_default/memory.md`。只有明确适用于所有画像的偏好和经验才能进入 Hermes 共享记忆。

共享源文件位于 `agents/workspace/`。OpenClaw 沿用 `bash agents/sync.sh` 同步到它的隔离工作区；
Codex 沿用 `developerInstructions`，OpenCode / 通用 ACP 沿用消息前缀注入方式，加载同一组 Markdown。
各适配器追加当前引擎、实际 Easel 根目录与权限说明，不将 OpenClaw 的能力假定为其它引擎的能力。
原生进程复用期间共享说明变更会使缓存失效，下一轮重新加载说明并续接原有会话。

## 各层说明

### Layer 1 — SOUL.md（常驻）
定义 agent 的**人格**（创作者的社媒内容"搭子"：懂策略、能上手、务实诚实）、沟通方式，以及一份**能力总览**，让 agent 心里有数、遇事先想"怎么帮他做成"而不是"我做不了"。通过对应适配器的常驻指令或每轮消息前缀提供。
保持精简且**类目级**：能力总览按五层写"能做什么"，**不写具体 skill 名**（避免像 weibo 那样过时）、也**不写"去调某某 skill"这类操作机制**（那属 AGENTS 与技能库）；语气是好伙伴，不是工具说明书。

### Layer 2 — AGENTS.md（常驻）
核心业务逻辑：五层分工、Plan Mode 触发规则、纵向编排原则、制作层执行全流程。
通过对应适配器的常驻指令或每轮消息前缀提供。是最重要的文件。

### Layer 3 — 运行时说明（半静态）
OpenClaw 由 `agents/sync.sh` 生成运行时项目根和 CONTEXT.md，换机器后重新同步。
Hermes 独立工作空间通过托管的 AGENTS.md 加载固定指令，留在业务工作目录，使用 `easel tool`、`easel run` 和 `easel python`。
其他原生适配器按请求构建运行时说明，执行项目脚本遵循所选引擎的工作目录约定。

### Layer 4 — SKILL（按需）
只有当 SKILL 被触发时才加载。加载顺序：
1. SKILL.md 主体（执行流程）
2. references/ 下的文件（按 SKILL.md 中的引用按需读取）
3. scripts/ 下的脚本（执行时调用，脚本本身不进 prompt）

> 五层 SKILL（含制作层）由当前 Agent 按需读取并直接执行，产出成品到 `outputs/`。
> OpenClaw 保留工作区技能同步，其他底座直接读取项目 `skills/builtin/` 和 `skills/shared/`。

## 设计原则

- 每层只管自己的事，不越界
- 常驻层（1-3）保持精简，控制 token 消耗
- SKILL 层按需加载，不用的不加载
- references/ 里的文件只在 SKILL 执行过程中被读取，不常驻
