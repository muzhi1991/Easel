# 单目录安装与技能更新

开发在仓库自己的 .venv 中进行。正式服务使用 ~/.local/share/easel 和其中独立的 .venv，安装目录不嵌套在开发目录或业务工作空间中。仅保留一个工作版本，升级前备份。账号、作品、配置和会话沿用[已迁移的业务工作空间](hermes-workspace.md)。开发目录原来的链接可以留给旧命令，但不要再用开发副本同步正式实例指令或启动第二个服务。

## 调用约定

- 保持工作目录不变，业务文件名相对工作目录。运行应用时工作目录是 ~/.easel。开发时先激活仓库 .venv，避免命中用户级启动器。
- 自写脚本使用 `easel python`，包括 `-c`、标准输入和模块。它能执行任意 Python，沿用调用方的权限，不是沙箱。不要把不可信输入拼成代码。
- 共享工具使用 `easel tool <脚本名>`，内置脚本使用 `easel run <技能目录名> <脚本名>`。脚本名省略 .py，命令不接受路径或链接。旧的 Python 加脚本绝对路径仍可用。不要自行设置账号变量。
- 技能内的 scripts、references、assets 相对于技能根，Markdown 链接相对于当前文档。共享工具通过命令调用。技能不要求任何引擎专有的变量或模板。
- 启动器采用指定安装目录的 Python，以隔离模式加载 CLI。子进程沿用当前解释器，设置 EASEL_ROOT 和局部 PATH，保留会话标识。Hermes 的 execute_code 和裸 python 不保证提供相同依赖。

```bash
easel doctor --runtime
easel python -c 'import easel, easel_media_adapters, PIL, sys; print(sys.executable)'
easel tool output_paths 'outputs/新项目/文章.md'
easel run gzh-design component_lint
```

## 首次部署或升级

1. 从已验证的 dev 部署包核对 SHA256SUMS。也可在已构建前端的仓库用 `python scripts/build_deployment_bundle.py --output-dir "$OUT"` 打包。包中只有提交过的程序及前端。核对未提交的实例改动，单独备份。确认没有排队、生成、发布或复盘任务，暂停写入，备份启动项、旧安装、Hermes 专属 profile、业务工作空间和用户级入口。保留 SQLite 配套文件。仅停止 Easel Web，不重启共享 Hermes Gateway。
2. 用独立临时目录解压。第一次只传 --workspace，升级必须传 --previous，指向仍在原位置的旧安装。以下命令使用 Bash 和 Python 3.10 以上版本，路径变量均为绝对路径。脚本只修改新解压的包，失败时保留旧安装。

```bash
set -e
APP="$HOME/.local/share/easel"
WS="$HOME/.easel"
mkdir -p "$HOME/.local/share" "$HOME/.local/bin"
STAGE=$(mktemp -d "$HOME/.local/share/easel-stage.XXXXXXXX")
tar -xzf "$BUNDLE" -C "$STAGE"
args=(--workspace "$WS")
if [ -d "$APP" ]; then args+=(--previous "$APP"); fi
python3 "$STAGE/easel/scripts/prepare_runtime.py" "${args[@]}"
```

3. 核对结果成功后才切换。先将已有安装整体移入仓库外的私有备份位置，确认 APP 不存在，再将 STAGE 下的 easel 移到 APP。虚拟环境在最终路径创建。依赖可用与已验证环境一致的 uv 约束文件。仅首次创建用户级符号链接，已有入口先核对指向，禁止覆盖陌生文件。

```bash
uv venv --python 3.13 "$APP/.venv"
uv pip install --python "$APP/.venv/bin/python" -e "$APP" -e "$APP/integrations/media-adapters"
uv pip check --python "$APP/.venv/bin/python"
ENTRY="$HOME/.local/bin/easel"
if [ -L "$ENTRY" ]; then
    test "$(readlink "$ENTRY")" = "$APP/bin/easel"
elif [ -e "$ENTRY" ]; then
    echo "已有其他启动器，保留原文件" >&2
    exit 1
else
    ln -s "$APP/bin/easel" "$ENTRY"
fi
cd "$WS"
"$HOME/.local/bin/easel" doctor --runtime
```

4. 仅为 Hermes easel profile 在 config.yaml 的 skills.external_dirs 列表中追加安装目录的 skills/builtin 绝对路径，保留其他目录。terminal.cwd 仍为业务目录。用 `hermes --profile easel config path` 核对。profile 本地技能优先，同名副本会遮蔽更新。首次迁移先将同名副本与当初分发版本、当前程序逐文件比较，把审核通过的学习内容合入安装目录。保留自创技能，把同名旧目录移到搜索范围之外的私有备份。不要用旧版种子同步重建副本。处理旧 shared 链接前先核对目标。
5. 部署后检查 `easel skills protected` 输出，用当前 profile 的内容锁保护发布、账号和有脚本的技能。保留原有锁。确认 skill_view 实际加载安装目录的文件。锁只能约束引擎工具，不是文件系统权限隔离。每次升级检查新增的保护项。

```bash
set -e
"$APP/.venv/bin/python" -I -m easel.commands.hermes_skills --lock-external
"$APP/.venv/bin/python" -I -m easel.commands.hermes_workspace
```

6. 核对 LaunchAgent 的 WorkingDirectory 和启动入口均指向 APP 及其 start-web-lan.sh，PATH 有 ~/.local/bin 的展开路径。修改 plist 后用 launchctl bootout 和 bootstrap 重新加载本用户的 Easel 项。检查进程目录、localhost 和 LAN，再从 Web 新建并恢复一轮会话，核对工具、账号拒绝和产物预览。使用 OpenClaw 时还要核对专用网关 /healthz，并跨过一个监测周期再次确认 Web 和网关。禁止以真实发布作探针。

## 学习成果与回滚

- `easel skills status` 列出与随包基线不同的文件。用 `easel skills diff` 在本地审阅或重定向导出文本差异，二进制文件单独备份。差异可能包含个人信息，不能直接提交。挑选通用经验在开发分支验证。
- .easel-baseline 保存程序包中 skills 的原始文件，位于技能发现目录外。更新逐文件比较，未修改的跟随新版，仅本地改过的保留，双方相同直接采用。双方改动不同则整批停止，先在离线副本中人工合并。技能目录内禁止放凭据，缓存、依赖目录和实例凭据不参与升级，重型 SDK 运行依赖需单独还原。
- 回滚前再次停写，备份新增学习内容和数据。移开失败安装，原目录原路径恢复旧安装、入口和启动项。首次迁移回退时恢复 profile 的外部目录、锁记录、同名副本与 shared 原链接。恢复对应托管指令及其版本记录，用旧入口启动并核对。不要覆盖业务数据、对话、用户新建的技能或无关配置。
