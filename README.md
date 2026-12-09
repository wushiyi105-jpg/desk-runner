# Desk Runner

在限定目录内生成会议纪要：模型起草、程序守边界、用户确认后写盘。

## 0.3.2 能做什么

- 新建任务只保存任务名、限定子目录、纪要文件名、会议原文与要求，状态为 `draft`，不写文件。
- `generate` 让模型生成 Markdown 纪要正文；程序校验不少于 80 字且包含 `## ` 小节，保存草稿与 SHA-256。
- `judge` 让模型判断 `usable / needs_work / blocked`；只有 `usable` 才能进入采用。
- 用户先点“采用这份纪要”，再点“写入限定目录”；程序再次校验路径与内容 SHA，写入后返回字节数、SHA-256 和目录文件清单。
- 写入先由存储领取并记录唯一写入意图，文件落盘后补记完成状态；替换失败回滚，数据库提交失败由启动恢复补齐，重复或并发写入不会先改文件。旧文件按原始字节恢复并核验摘要；恢复失败或目标被第三方改写时保留现场，进入 `recovery_required`，不显示“已回滚”。恢复补记完成若再次遇到短暂提交失败，记录版本与写入意图版本会在同一事务内同步推进；故障解除后下一次启动可继续完成，且重复恢复不会二次提交。
- `explain` 解释判断依据；`observe` 在最多 4 步内调用 `list_workspace / read_file / check_scope / finish`。
- 每次模型调用先进入预览页，展示端点、模型、系统提示、用户输入、输出上限与超时；确认后才发送。
- 配置或记录在确认前发生变化，返回 409 并作废原请求，不静默重试、不自动换模型。
- BYOK Key 使用 AES-GCM 加密保存，页面、导出和运行输出均不回显明文。
- 导出从 run 固化的非敏感外发事实派生：请求尝试、已发送/已响应、模型调用成功、产物校验成功、请求与实际模型、端点来源。历史导出不读取当前设置；环回端点不自动判定为合成模型，无法确认时写 `unknown`。

## 状态流

`draft → generated → reviewed → approved → writing → completed`

恢复失败时进入 `recovery_required`，保留待写意图和现场；重试核验通过后回到 `approved`。模型判断 `needs_work` 时进入 `needs_work`，`blocked` 时进入 `blocked`；两者都不能采用。`archived` 只允许在生成后归档。

## 本地运行

```bash
python -m app.cli demo
python -m app.cli serve --port 8080
```

默认数据库 `data/app.db`，默认限定根目录 `data/desk-root`；可用 `APP_DB`、`DESK_ROOT` 或 `serve --db` 覆盖。Key 文件与数据库同目录，名为 `.desk-runner-key`。

## 页面

- `/` 落地页
- `/app` 工作台
- `/app/tasks` 任务列表
- `/app/tasks/new` 新建纪要
- `/app/tasks/{id}` 任务详情（生成 / 判断 / 解释 / 观察 / 采用 / 写入 / 恢复 / 归档 / 导出）
- `/app/tasks/{id}/export` 导出 JSON
- `/app/tasks/{id}/recover` 重试核验恢复旧文件
- `/app/ai` 模型运行与待确认
- `/app/ai/runs/{id}` 运行详情
- `/app/ai/pending/{id}` 外发前确认
- `/app/settings/ai` BYOK 设置
- `/help` 使用说明
- `/api/health` 版本探针

## 测试与证据

```bash
python -m unittest discover -s tests -v
python -m ruff check app tests scripts
python scripts/ui_evidence.py --out ui-evidence
```

UI 证据只访问脚本自建的环回合成模型，不使用真实 Key、真实模型或客户数据。`ui-evidence/manifest.json` 记录模型调用次数、写盘回执、越界拒绝、配置漂移 409、恢复失败/重试、设置变更后历史端点不变、观察工具序列、移动端溢出检查和文件 SHA-256。

## 边界

- 模型不能直接写文件；写盘只发生在用户确认后的程序执行。
- 只允许限定根目录内的相对路径，拒绝绝对路径和 `../` 越界；文件名必须是 `.md`。
- 没有模型生成和判断的纪要不能采用；没有采用的纪要不能写入。
- 正文与模型生成版本的 SHA-256 不一致时拒绝写入。
- 失败不会自动重试、不会静默切换模型。

作者：shiyi
