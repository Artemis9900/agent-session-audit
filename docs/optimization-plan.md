# 改造说明：agent-session-audit

## 合并来源

| 上游项目 | 合并后的能力 |
|---|---|
| ctxray/ctxray | 工具调用、提示词、token/上下文统计，敏感模式命中计数 |
| monk1337/clicodelog | JSONL/Markdown 会话解析、目录扫描、`list` 会话列表 |
| thomaschill/unclog | 上下文文件字节数、条目数、重复行与臃肿度评级 |

## 新增与改动

1. 统一 JSONL 解析模型，支持 `content`/`message`/`text` 别名、content block 列表、`tool_use` 调用、`tool_calls`、`usage` token 字段。
2. 新增提示词计数与用户提示词计数。
3. 新增 token 上报/估算分离统计，明确区分真实上报值与启发式估算值。
4. 新增上下文窗口参数 `--context-window`，输出累计 token 占比和单会话最大占比。
5. 新增敏感模式命中计数；报告不包含原始对话文本和匹配到的密钥值。
6. 合并上下文文件审计与评级，输出 JSON 或 Markdown 报告。
7. 新增 `list` 命令，只展示会话元数据，不输出正文。
8. `__init__.py` 不导入 `cli`，避免模块入口 RuntimeWarning。
9. `pyproject.toml` 为 `click` 增加依赖上界，并提供 `dev` 可选依赖。

## 未做/限制

- 不提供原始对话 `show` 命令，避免默认把日志内容打印到终端。
- 不实现具体厂商的私有会话格式转换。
- 不做模型 tokenizer 精确计数。

## 验证

- `python -m pytest -q`：19 个测试通过。
- 真实 CLI 示例：3 个会话/上下文文件，统计出 4 次工具调用、171 token、17.1% 累计窗口占比，并生成 Markdown 报告。
