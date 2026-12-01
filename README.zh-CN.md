# GitHub Copilot for Mac 汉化补丁

把 **GitHub Copilot.app（macOS 版）** 的界面翻译成简体中文。

> 与 GitHub 无关的第三方社区项目。GitHub、Copilot 是 GitHub, Inc. 的商标。
> 本仓库只分发我们自己的翻译词典和补丁脚本，**不包含 GitHub 的任何原文件或修改后的文件**。

## 适用版本

- **GitHub Copilot.app 1.5.0，macOS arm64（Apple Silicon）**
- 其它版本可能也能用：补丁脚本会动态定位资源表，不依赖写死的偏移量。但每次官方更新后都需要重新打补丁（更新会把应用还原成英文原版）。

## 工作原理

Copilot.app 是 Tauri 2 应用，界面以 brotli 压缩的 JS 包形式嵌在主可执行文件 `Contents/MacOS/github` 里，由一张 32 字节/条的资源表索引：

```
name_ptr u64, name_len u64, data_ptr u64, data_len u64
```

补丁脚本会：

1. 从 Mach-O 头动态定位资源表（1,564 条，含 1,283 个 JS 包）；
2. 解压每个 JS 包，按 `dict/zh-CN.json` 替换界面文案；
3. 只替换**完整字符串字面量**（`` `英文` `` / `"英文"` / `'英文'`），不碰子串、不碰代码标识符；
4. 用 brotli 重新压缩，新包必须能塞进原长度 + 到下一个包的空隙，否则**跳过该包**（原样保留英文，上报）；
5. 写回前先备份原二进制，可一键还原。

## 翻译规模

- 从 1,283 个 JS 包中抽出 386,297 条候选字面量，筛选后词典共 **1,483 条**；
- 覆盖主界面（会话、拉取请求、设置、沙箱、自动化、画布/图表等）最常见的文案；
- 实测（dry-run，官方 1.5.0 原版）：1,283 个 JS 包中有 **285 个会被改动，共 9,718 处替换**；另有 **7 个包因压缩后仍比原版大 2–19 字节而跳过**（保留英文，共 15 处替换未覆盖）；1,483 条词典全部至少命中一次；
- 产品名（GitHub、Copilot、MCP、Power BI 等）、快捷键、文件路径、代码标识符、`${...}` 占位符**不翻译**；
- 图表类型等歧义单词（如 `Line`、`Bar`，在图表库里同时是代码枚举值）只在应用自身代码中替换，三方库包里跳过（见 `protected.json`）。

## 使用方法

需要 Python 3（自带 brotli 模块：`pip install brotli`），以及 macOS 自带的 `codesign`。建议先在**应用的副本**上测试，确认无误再对 `/Applications` 里的正式版操作。

```bash
# 1. 先看 dry-run 报告（不写任何文件）：会告诉你多少包会被改、多少包因塞不下而跳过
python3 patch.py --app "/Applications/GitHub Copilot.app" --dry-run

# 2. 确认无误后正式打补丁（自动先备份原二进制到 ~/.github-copilot-zh/backup/）
python3 patch.py --app "/Applications/GitHub Copilot.app" --apply

# 3. 重新签名（必须，否则 macOS 可能拒绝启动）
codesign --force --deep --sign - "/Applications/GitHub Copilot.app"

# 4. 打开应用检查
open "/Applications/GitHub Copilot.app"
```

还原英文：

```bash
python3 patch.py --app "/Applications/GitHub Copilot.app" --restore ~/.github-copilot-zh/backup/github.1.5.0.bak
codesign --force --deep --sign - "/Applications/GitHub Copilot.app"
```

其它选项：

```bash
# 对每个改动后的包跑 node --check 做 JS 语法校验（较慢）
python3 patch.py --app "/Applications/GitHub Copilot.app" --dry-run --validate

# 把报告写成 JSON
python3 patch.py --app "/Applications/GitHub Copilot.app" --dry-run --report report.json
```

## 注意事项（必读）

1. **重新签名会丢失 entitlements。** 原应用带有 embedded provisioning profile 与 entitlements；`codesign --sign -` 是临时（ad-hoc）签名，会丢掉这些权限，某些功能（如推送、特定系统集成）可能受影响。**目前未经实测验证打补丁后的应用能否正常启动**——请先在副本上测试。
2. **部分文案无法汉化。** 服务端下发的文本（如模型返回、部分远程内容）不在本地包里，改不了。
3. **个别包可能因体积塞不下而跳过。** 资源包与它们的名字字符串在 `__TEXT.__const` 里是紧密排列的，基本没有空隙；中文通常比英文略长，因此只有压缩后不比原版大的包才能打补丁。实测 1.5.0 有 7 个包因此跳过（保留英文，dry-run 报告会列出）。
4. **歧义词风险。** 单个英文单词（如 `Line`、`State`、`Sort`）在某些包里既是界面标签也是代码里比较的值；脚本只替换完整字面量，但仍有极小概率改到代码逻辑。`protected.json` 已把已知的图表/代码歧义词排除在三方库包之外；如发现某功能异常，请先还原并反馈。
5. **每次官方更新后重打补丁。** 更新会替换整个二进制，汉化随之消失；更新后用新版词典重新跑一遍即可（脚本会自动找新版的资源表）。
6. **先备份。** `--apply` 会自动备份原二进制到 `~/.github-copilot-zh/backup/github.<版本>.bak`；也可以手动复制一份 `.app` 备用。

## 仓库内容

| 文件 | 说明 |
|---|---|
| `patch.py` | 补丁工具（定位资源表、解压/替换/重压缩、备份、还原） |
| `dict/zh-CN.json` | 中英对照词典（1,483 条） |
| `protected.json` | 在三方库包中跳过的歧义词表 |
| `README.md` / `README.zh-CN.md` | 说明文档（英文/中文） |
| `LICENSE` | MIT |

## 参与贡献

- 补充/修正翻译：改 `dict/zh-CN.json`（`entries` 是 `[英文, 中文]` 对，按英文长度降序排列；`${...}` 占位符必须原样保留）。
- 发现某条翻译导致功能异常：在 `protected.json` 的 `global_skip` 或 `tier2_skip` 里加上该英文原文，并说明是在哪个功能里出的问题。
- 适配新版本：更新 `dict/zh-CN.json` 的 `target_version`，跑一遍 dry-run，把报告贴到 issue 里。

## 验证情况（在 Linux 虚拟机上对官方 1.5.0 原版实测）

已验证：

- 资源表可动态定位（1,564 条，文件偏移 0x2263bb00），与预先分析结果一致；
- dry-run：285 个包改动、9,718 处替换、7 个包因体积跳过，词典 1,483 条全部命中；
- 在下载的原版副本上实际执行 `--apply`：备份 MD5 与原二进制一致；打补丁后的二进制重新解析出完整的 1,564 条资源表，1,564 个名字字符串与原版完全一致，全部数据包均可正常 brotli 解压；
- 对改动最大的 5 个包（App、catalog、useWebSocketTransport、WorkspacePrFeedbackDrawer、gemoji）抽查：中文已写入，`node --check` 语法校验通过；
- 幂等性：对已打补丁的副本再跑一次 dry-run，结果为 0 改动；
- 还原：`--restore` 后二进制 MD5 与原版完全一致（验证过两次）。

**尚未验证（需要 Mac 实测）：打补丁并重新签名后，应用能否正常启动、界面是否正常显示中文、各项功能是否正常。** 请先在应用副本上测试，确认无误再动正式版。测试中发现的一个真实教训：第一版补丁曾按“包与包之间的空隙”估算可增长空间，结果覆盖了 72 个资源名字字符串（已修复：现在按“下一个被占用的对象”计算，名字字符串也算占用；修复后复测名字全部完好）。

## 免责

本项目按“现状”提供，不作任何保证。修改官方应用二进制可能违反 GitHub 的使用条款；请自行评估风险。打补丁前请备份。
