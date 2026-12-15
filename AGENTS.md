# Agent 工作约定

开始修改前，阅读 [Fork 维护流程](docs/fork-maintenance.md) 和 [贡献指南](CONTRIBUTING.md)。分支职责、官方同步、验证和运行更新以维护文档为准。

- 本仓库是官方 Easel 的 fork；`upstream` 是官方，`origin` 是用户的 fork。
- `main` 只跟随官方；`dev` 汇总已经验证的本地修改，是当前运行分支。
- 在当前项目目录直接切换分支开发，默认不创建额外的 Git worktree。从 `dev` 创建 `feature/*`、`fix/*` 或 `sync/*` 分支，验证后推送到 `origin`。官方同步使用 `sync/*`。
- 合并时在原目录切回 `dev`，合并已验证的分支并推送。不要 rebase 或强推公共 `dev`。目录也供运行服务使用，避免影响正在执行的任务。
- 配置、密钥和用户实例状态不提交 Git；不要覆盖已有未提交文件或无关服务配置。
- [Dev CI](docs/fork-maintenance.md#dev-ci-与部署包) 日常只自动检查 Linux 和前端。仅在重要版本验收或需要验证 macOS 兼容性时手动运行完整检查。

媒体适配、迁移与效果验证另见 [媒体适配器维护文档](docs/media-adapters.md)。修改维护规则时更新对应文档，避免在此重复维护完整操作步骤。

手机 Safari / PWA 的模拟器操作、临时网络接入与恢复见 [vphone 测试方法](docs/vphone-testing.md)。
