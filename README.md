# agent-session-audit

离线审计本地 AI 智能体会话日志：统计工具调用、提示词、token/上下文占用，并附带提示词文件臃肿度检查。合并了 `ctxray`、`clicodelog`、`unclog` 三者的用途。

## 功能

- 解析通用 JSONL 会话日志和 Markdown 会话笔记；目录递归扫描。
- 统计：
  - 记录数、消息数、提示词数（`user`/`system`/`developer`）与用户提示词数；
  - 工具调用总数与按工具名分组（支持顶层 `tool`、`tool_name`、`tool_calls` 以及 content block 中的 `tool_use`）；
  - 上报 token 与启发式估算 token；
  - 累计 token 相对 `--context-window` 的占比、单会话最大占比；
  - 敏感模式命中次数（只输出模式编号，不输出命中的密钥原文）。
- 合并 `unclog` 的上下文文件审计：统计 Markdown/YAML/JSON 的字节数、条目数、重复行和 `compact`/`moderate`/`bloated` 评级。
- 支持文本、JSON 输出，支持写入 `.json` 或 `.md` 报告。
- `list` 只列会话元数据，不打印对话正文，避免终端泄漏日志内容。

## 安装

```bash
python -m pip install .
# 开发与测试
python -m pip install -e ".[dev]"
```

依赖上界：`click>=8.1,<9`。安装后命令为 `agent-session-audit`，也可以使用 `python -m agent_session_audit`。

## 使用示例（真实运行输出）

`examples/sessions` 包含一个 JSONL 会话、一个 Markdown 会话笔记和一个 `CLAUDE.md` 规则文件。

```bash
python -m agent_session_audit audit examples/sessions --context-window 1000 --report examples/out/report.md
```

```text
Agent Session Audit
Sessions: 3 | Records: 13 | Messages: 13 | Prompts: 1 (user 1)
Tool calls: 4 | Tools: read_file=2, run_tests=2
Tokens: 171 (reported 122, estimated 49) | window 1000 | volume/window 17.1% | max session 12.2%
Suspicious pattern hits: 0
Context files: 2 | grade=compact | bytes=181 | duplicate lines=2
- claude.jsonl: claude-code | 修复登录问题 | messages=6 tools=4 tokens=122
- CLAUDE.md: markdown | 项目规则 | messages=4 tools=0 tokens=28
- release-notes.md: markdown | 发布检查 | messages=3 tools=0 tokens=21
  context CLAUDE.md: entries=5 bytes=102 duplicate_lines=2
  context release-notes.md: entries=4 bytes=79 duplicate_lines=0
```

列出会话（不输出正文）：

```bash
python -m agent_session_audit list examples/sessions
```

```text
[0] claude-code | 修复登录问题 | records=6 | claude.jsonl
[1] markdown | 项目规则 | records=4 | CLAUDE.md
[2] markdown | 发布检查 | records=3 | release-notes.md
```

机器可读输出：

```bash
python -m agent_session_audit audit examples/sessions --json
```

## 与上游项目的关系

本仓库是独立重写与功能合并，不是任何上游项目的官方仓库，未复制上游源码。上游许可证均为 MIT，版权归各上游作者所有：

- [ctxray/ctxray](https://github.com/ctxray/ctxray)（MIT）：工具调用、提示词、上下文增长统计与敏感模式提示。
- [monk1337/clicodelog](https://github.com/monk1337/clicodelog)（MIT）：本地会话日志发现、JSONL/Markdown 解析与会话列表。
- [thomaschill/unclog](https://github.com/thomaschill/unclog)（MIT）：提示词/MCP/skill 文件的体积、条目、重复度审计。

本实现的 MIT 许可证见 [LICENSE](LICENSE)。

## 限制说明

- 只解析通用 JSONL/Markdown 结构，不内置任何厂商私有目录布局；特殊字段需要先转换成通用字段。
- token 估算规则为 CJK 字符约 1 token、其他字符约 4 字符 1 token，仅是启发式，不等同于具体模型 tokenizer。
- `volume/window` 是所有会话 token 的累计量与单个上下文窗口的比值，不代表任意时刻的真实上下文占用；单会话占比见 `max_session_utilization`。
- 如果同一次工具调用同时以 `tool_use` 块和带 `tool` 字段的结果记录出现，会被分别计数；可在日志预处理时去掉结果记录中的 `tool` 字段。
- Markdown 会话文件既会作为会话统计，也会被当作上下文文件审计。
- 上下文文件审计只扫描输入目录第一层（与 `unclog` 的原始行为一致）；会话日志扫描是递归的。
- 敏感模式检测是正则启发式，不保证覆盖全部密钥格式，也不会修改或脱敏原始日志文件。

## 开发与测试

```bash
python -m pytest -q
```

实测结果：`19 passed`。
