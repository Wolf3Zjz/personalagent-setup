# 只读适配器模板

哨兵脚本本身只读本地文件或公开 HTTPS，不保存登录状态。真要盯 GitHub issue、需要 token 的接口、或想让「同 ID 内容变化」也重新触发，就在哨兵前面加一层只读适配器：定时拉取 → 写成 JSONL 快照 → 哨兵读快照。三个现成模板在 `scripts/adapters/`，都是标准库、只读、原子写（临时文件 + 替换，哨兵不会读到写一半的文件）。

| 模板 | 盯什么 | 凭据 |
|---|---|---|
| `github_issues.py` | 某仓库的 issue（可按 label/state 过滤，自动排除 PR） | 可选，环境变量 `GITHUB_TOKEN` |
| `rss_feed.py` | RSS 2.0 / Atom 订阅源 | 无（公开源） |
| `json_api.py` | 任意需要 token 的 JSON 接口 | 环境变量，`--token-env` 指定变量名 |

共同约定：

- **事件 id 带版本号**。GitHub 用 `仓库#编号:updated_at`，RSS 用 guid + 内容哈希，JSON API 用 `--version-field`（如 `updated_at`，没有就用内容哈希）。这样 issue 编号不变、状态从 open 变 blocked 时，id 变了，哨兵会重新触发——这是新手第一周最容易踩的坑，见[工作流](workflows.md)开头的警告。
- **token 只走环境变量**，由调度器的安全存储注入。不要写进命令行、仓库、台账或聊天。`json_api.py` 在 `--token-env` 指向的变量为空时直接报错退出，不会裸奔请求。
- **先离线验**：三个模板都支持 `--input-file` 读一份保存好的响应，先用假数据跑通，再接真实源。
- 适配器失败时保留旧快照并让调度器看到非零退出；不要把旧快照当新心跳。哨兵心跳只证明读到了文件，不能证明上游还在更新。

## GitHub Issues

```bash
# token 可选：公开仓库可不设；私有仓库或怕限流就设
GITHUB_TOKEN=... python scripts/adapters/github_issues.py \
  --repo owner/name --me 你的登录名 --out /srv/pa/issues.jsonl
python scripts/sentinel.py --db /srv/pa/events.sqlite --stream issues \
  --source /srv/pa/issues.jsonl --format jsonl --target 你的登录名 --rule blocked
```

带 `blocked` label 的 issue 映射为 `status=blocked`，assignee 映射为 `target`，`--me` 命中 assignee 时 `mentions_me=true`。

## RSS / Atom

哨兵也能直接读公开 RSS（`--format rss`）。需要版本化 id（条目被编辑也触发）或本地快照时用适配器：

```bash
python scripts/adapters/rss_feed.py --url https://example.com/feed.xml --out /srv/pa/feed.jsonl
python scripts/sentinel.py --db /srv/pa/events.sqlite --stream feed \
  --source /srv/pa/feed.jsonl --format jsonl --rule all
```

## 需要 token 的 JSON API

```bash
MY_API_TOKEN=... python scripts/adapters/json_api.py \
  --url https://api.example.com/tickets --token-env MY_API_TOKEN \
  --items-path data.items --id-field id --title-field title \
  --status-field status --target-field assignee \
  --version-field updated_at --out /srv/pa/tickets.jsonl
```

字段名按你的接口改；`--auth-scheme` 默认 `Bearer`，接口要求裸 token 时传空字符串。

## 调度顺序

适配器和哨兵排同一个周期、适配器在前（或错开一分钟）：适配器先刷新快照，哨兵再 poll。调度写法见[调度与停用](scheduling.md)。
