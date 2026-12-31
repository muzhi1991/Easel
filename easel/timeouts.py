"""统一超时常量（秒）——CLI / Web / skill 三入口单一真相源。

此前三处各写各的（skill.py=900、web 非流式 chat=300、cli chat=7200），
同一个任务经不同入口会被不同超时掐断、行为不一致。收敛到这里，一处改全生效。

- 制作层 SKILL（生视频 / 多镜合成）由 OpenClaw 自己执行，可能跑很久 → 给足预算。
- 直接执行层（发现 / 策划 / 发布 / 归因）较快。
- chat 入口可能中途触发制作层任务 → 按制作层预算，别被 turn 超时掐断。
"""

TIMEOUT_HARNESS_CANCEL = 2      # 协议取消收尾预算，超时后仍清理本机进程树
TIMEOUT_ENV_INSPECTION = 240
TIMEOUT_REMOTION_PROBE = 110
TIMEOUT_REMOTION_CLEANUP = 5
TIMEOUT_MODEL_TOOL_PROBE = 60
TIMEOUT_CODEX_DIAGNOSTICS = 25
TIMEOUT_CODEX_PROBE = 60
TIMEOUT_CODEX_LOGIN = 600

# 热点采集预算；用户可在来源配置中覆盖单次采集预算。
TIMEOUT_TREND_COLLECT = 20
TIMEOUT_TREND_MAX = 120
TIMEOUT_TREND_UPSTREAM = 8
TIMEOUT_TREND_STARTUP = 2
TIMEOUT_TREND_SCRIPT_CHECK = 5
TIMEOUT_TREND_CPU = 30
TIMEOUT_TREND_CONFIG_LOCK = 1
TIMEOUT_TREND_BUSY_WAIT = 0.1
TIMEOUT_TREND_BUSY_RETRY = 1
TIMEOUT_TREND_FAILURE_RETRY = 30
TREND_POLL_INTERVAL = 0.02

TIMEOUT_PRODUCE = 7200   # 制作层：生视频 / 多镜合成给足时间
TIMEOUT_DIRECT = 300     # 轻量直接执行层
TIMEOUT_CHAT = TIMEOUT_PRODUCE   # chat 可能中途触发制作任务，按制作层预算
TIMEOUT_LOCAL_AGENT_CONFIG = 25  # 本机 Agent 插件发现、登录检查、配置校验

TIMEOUT_HERMES_SKILL_LOCK = 30  # 逐个写入 Hermes 技能内容锁
TIMEOUT_LOCAL_AGENT_INSTALL = 300  # 官方 Codex 插件首次安装及实例登记

TIMEOUT_CHAT_MEDIA = 10  # 对话结束后读取本轮媒体引用；不重新调用模型
TIMEOUT_WEB_PUSH = 10    # 推送失败不重发，不阻塞对话流

TIMEOUT_GATEWAY_CHECK = 5  # Web 运行时检查专用网关的间隔
TIMEOUT_GATEWAY_PROBE = 3  # 专用网关 HTTP 健康探测
TIMEOUT_GATEWAY_START = 90  # 包含适配器及网关冷启动的上限
TIMEOUT_WEB_SHUTDOWN = 10  # 托管 Web 子进程收到停止信号后的等待上限

TIMEOUT_CHANNELS_DRAFT_READY = 300  # 视频号上传转码与草稿按钮就绪
TIMEOUT_CHANNELS_DRAFT_RESULT = 20  # 单次草稿提交的结果提示；超时不重投

TIMEOUT_LOGIN_NAVIGATION_SLOW = 30    # 视频号/X 等慢平台或代理登录与身份校验导航等待
TIMEOUT_X_LOGIN_SETTLE = 20           # X 代理冷启动 SPA 页面稳定等待
TIMEOUT_CHANNELS_ACCOUNT_SETTLE = 45  # 视频号身份接口与页面稳定等待

TIMEOUT_ACCOUNT_WHOAMI_XHS = 35     # 小红书账号身份校验
TIMEOUT_ACCOUNT_WHOAMI_SHORT = 40   # 抖音/公众号账号身份校验
TIMEOUT_ACCOUNT_WHOAMI = 60         # 通用 Web 平台账号身份校验
TIMEOUT_ACCOUNT_WHOAMI_SLOW = 95    # 视频号(30s 导航 + 45s 身份等待)与 X(30s 导航 + 20s 稳定) + 浏览器启停缓冲

TIMEOUT_RUN_STORE = 5           # 本地任务账本等待 SQLite 写锁的上限


TIMEOUT_WINDOWS_GATEWAY_START = 120
TIMEOUT_GATEWAY_RESTART_OVERHEAD = 30


def gateway_start_timeout(configured=None):
    """Windows cold-start budget shared by the launcher and Web supervisor."""
    if configured is None:
        import os
        configured = os.getenv('EASEL_GATEWAY_START_TIMEOUT_SEC', '')
    value = configured.lstrip('0')
    seconds = int(value) if value.isascii() and value.isdigit() and len(value) <= 3 else 0
    return seconds if 15 <= seconds <= 600 else TIMEOUT_WINDOWS_GATEWAY_START


def gateway_restart_timeout(windows, configured):
    """Allow the script's entire startup budget plus process stop and probing."""
    budget = gateway_start_timeout(configured) if windows else TIMEOUT_GATEWAY_START
    return budget + TIMEOUT_GATEWAY_RESTART_OVERHEAD

TIMEOUT_WECHAT_CARD_UPLOAD = 180  # 等待公众号贴图逐张上传回执
TIMEOUT_WECHAT_DRAFT = 30         # 贴图编辑器加载、保存和读回，单步预算
