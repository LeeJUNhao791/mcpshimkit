# mcpshimkit

[![CI](https://github.com/LeeJUNhao791/mcpshimkit/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/LeeJUNhao791/mcpshimkit/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/LeeJUNhao791/mcpshimkit)](https://github.com/LeeJUNhao791/mcpshimkit/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[English](README.md) | **简体中文**

**将导出的 MCP 工具目录编译为独立的 Python 命令行脚本和精简的 `SKILL.md`。**

> 稳定版 [**v0.1.0**](https://github.com/LeeJUNhao791/mcpshimkit/releases/tag/v0.1.0)：可在全新虚拟环境中从源码安装（`pip install --no-deps .` 或 `pip install --no-deps -e .`），或通过 `PYTHONPATH=src python -B -m mcpshimkit` 直接运行。GitHub 标签 `v0.1.0` 与 `pyproject.toml` 中的 `0.1.0` 一致；`mcpshimkit --version` 输出 `mcpshimkit 0.1.0`。

*纯 Python 3.11+ 标准库 &middot; 零第三方运行时依赖 &middot; 100% 离线确定性内核 &middot; 跨平台（Linux / macOS / Windows）*

[离线演示输出](docs/assets/mcpshimkit-demo-transcript.txt)

![mcpshimkit 15 秒离线样例 · Token 数按字符估算](docs/assets/mcpshimkit-demo.gif)

![mcpshimkit 编译前后上下文预算对比](docs/assets/mcpshimkit-demo.svg)

---

## 为什么需要 `mcpshimkit`？

工具目录会占用上下文空间。内置的 42 个工具示例可用于比较原始目录和精简说明的估算长度。

`mcpshimkit` 将导出的 MCP 工具目录编译为**独立的 Unix CLI 垫片脚本** + 极简 **`SKILL.md`（约 150–300 tokens）**，让 Agent 按需通过 `--help` 发现带类型的参数：

1. **`audit`** — 精确统计原始字节数、压缩 JSON Schema 字节数、估算 token 数（透明采用本地确定性启发式 `ceil(chars / 4)`）、编译后 `SKILL.md` token 数、各 Server 占比及压缩率。
2. **`compile`** — 以只创建（create-only，拒绝覆盖与软链接）方式输出 `manifest.json`（记录输入 SHA-256 与 Server/环境变量白名单）、零依赖独立脚本 `bin/mcpshimkit_shim.py` 及每个工具的 `bin/<tool>.py` 包装器（自动根据 JSON Schema 生成 `--help`），并可通过 `--emit-skill` 生成超轻量 `SKILL.md`。
3. **`run`** — 确定性校验工具参数（`required` / `type` / `enum` / `additionalProperties`）；支持 `--replay-cassette` 离线回放（兼容 JSON / JSONL 与 `mcp-vcr` 概念）以及显式 `--stdio-cmd` + `--allow-env` 环境隔离的单次 stdio JSON-RPC 2.0 调用；内置 `--jq-path` 结构化提取、`--max-lines`/`--max-chars` 上下文余量守卫 + 只创建 `--overflow-dir` 溢出落盘，以及默认开启的 `--redact` 宿主机路径与密钥前缀脱敏。

---

## 15 秒快速上手

### 免安装直接运行

```bash
PYTHONPATH=src python -B -m mcpshimkit --version
python -B examples/run_demo.py
```

### 可选本地安装

```bash
python -m pip install --no-deps -e .
mcpshimkit --version
```

### 核心工作流示例

```bash
# 1. 审计 3-Server / 42-工具 MCP 目录（~17,904 原始 tokens -> ~289 SKILL.md tokens）
mcpshimkit audit examples/multi-server-catalog.json --json

# 2. 编译至全新目录，生成独立 CLI 垫片与精简 SKILL.md
mcpshimkit compile examples/multi-server-catalog.json --out ./compiled --emit-skill --json

# 3. 按需查看任意工具的类型化 Schema 参数（零常驻提示词膨胀）
python ./compiled/bin/gh_get_issue_logs.py --help

# 4. 通过离线 cassette 回放执行，启用输出余量截断、只创建溢出文件与自动脱敏
mcpshimkit run ./compiled/manifest.json gh_get_issue_logs \
  --arg repo=acme/widget --arg issue_number=402 \
  --replay-cassette examples/sample-cassette.jsonl \
  --max-lines 12 --overflow-dir ./overflow --redact

# 5. 在输出进入 LLM 上下文前通过 --jq-path 精准过滤字段
mcpshimkit run ./compiled/manifest.json gh_list_issues \
  --arg repo=acme/widget --arg state=open \
  --replay-cassette examples/sample-cassette.jsonl \
  --jq-path 'items[].title'

# 6. 通过本地模拟服务器演示单次 stdio 调用，不访问 GitHub
mcpshimkit run ./compiled/manifest.json gh_list_issues \
  --arg repo=acme/widget --arg state=open \
  --stdio-cmd "python -B examples/mock_stdio_mcp.py" --json
```

---

## CLI 参考与三态退出码契约

| 命令 | 用途 | 关键参数 |
| --- | --- | --- |
| `mcpshimkit audit <catalog.json>` | 对比原始/压缩 Schema 与编译后 `SKILL.md` 的字节与估算 token | `--json`, `--out <new-file>` |
| `mcpshimkit compile <catalog.json> --out <new-dir>` | 生成 `manifest.json`、独立 `bin/` 垫片与可选 `SKILL.md` | `--emit-skill`, `--allow-server <name>`, `--allow-env <VAR>`, `--json` |
| `mcpshimkit run <catalog_or_manifest.json> <tool>` | Schema 校验、回放/stdio 执行、过滤、截断与脱敏 | `--arg k=v`, `--args-json`, `--replay-cassette`, `--stdio-cmd`, `--allow-env`, `--jq-path`, `--max-lines`, `--max-chars`, `--overflow-dir`, `--redact` / `--no-redact`, `--strict-output-guard`, `--json` |

### 三态退出码契约

| 退出码 | 状态 | 含义 |
| :---: | :---: | :--- |
| `0` | `ok` | 执行成功，且满足全部 Schema 校验与输出余量守卫规则。 |
| `1` | `blocked` | 策略拦截（如未放行的 Server/环境变量）、上游工具返回错误（`E_TOOL_ERROR`），或触发 `--strict-output-guard` 严格拦截。 |
| `2` | `unable` | CLI 参数或 Schema 校验失败、输入文件缺失/软链接/超限/JSON 损坏、回放未命中，或只创建 `--out` 目标已存在。 |

---

## 诚实边界（Honest Boundaries）

`mcpshimkit` 专注于轻量、离线与确定性，**不会**替代以下场景：

- **长连接有状态 MCP 会话**：`--stdio-cmd` 采用干净的单次 `initialize` -> `tools/call` -> 终止生命周期，不适用于需要跨调用维持常驻浏览器标签页、交互式调试会话或长连接订阅流的有状态 MCP Server。
- **交互式 OAuth 浏览器授权与远程流式鉴权**：`mcpshimkit` 零网络调用，不承担 OAuth 浏览器登录弹窗或远程令牌自动续期。
- **厂商计费分词器**：所有 token 估算均明确采用 `ceil(chars / 4)` 确定性本地启发式，仅用于可复现的上下文预算对比，不构成任何模型厂商的精确计费承诺。
- **语义级提示词安全**：默认开启的 `--redact` 确定性清理常见宿主机用户路径（`C:\Users\*`、`/Users/*`、`/home/*`）及密钥前缀（`ghp_`、`github_pat_`、`sk-`、`AKIA`、`AIza`），但不负责检测任意无固定格式机密或语义级提示注入。

---

## 本地验证

```bash
PYTHONPATH=src python -B -m unittest discover -s tests -v
python -B examples/run_demo.py
```

另见 [CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md)、[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)、[CHANGELOG.md](CHANGELOG.md) 与 [LICENSE](LICENSE)。
