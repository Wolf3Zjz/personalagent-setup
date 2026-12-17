# 版本记录

## 2.1.0 · 2026-12-17

按外部评审改进「拿到手就能用」：

- 新增只读适配器模板 `scripts/adapters/`：GitHub Issues、RSS/Atom、需 token 的 JSON API（token 只走环境变量）。事件 id 带版本号（updated_at / 内容哈希），同 ID 状态变化也会重新触发；原子写 JSONL，支持 `--input-file` 离线验。说明见 `references/adapters.md`。
- 「同 ID 变化不重新触发」警告提到 workflows.md 开头，附 open→blocked 示例。
- Windows：`--wake-cmd-env` 支持 .bat/.cmd 接收端（自动经 cmd.exe，事件仍走 stdin）；scheduling.md 给出可照抄的任务计划程序完整例子（注册、回读验证、停用）与 receiver.bat 示例。
- README 顶部明示同机 watch 发现不了整机停摆，需宿主之外的看门狗。
- 许可证与 README 补明：公司/团队使用或商用请联系作者 ZJackie 取得授权。
- 新增适配器与 .bat 唤醒测试（离线）。无状态库/参数不兼容变更，2.0.0 的库可继续用。

## 2.0.0 · 2026-12-17

### 升级前请读

本版变更了状态库绑定、参数和统计字段。先停旧任务并备份，核对旧队列，使用新库建立基线，单独对账切换窗口。旧版的模型次数图表需要改用接收端记录。

| 1.3 | 2.0 |
|---|---|
| --wake-cmd-env 指向 shell 文本 | 改为 JSON 参数数组，绝对路径，事件仅通过 stdin |
| 从本地队列切换投递可能自动补发 | 不同路由绑定不同库，不自动回放 |
| model_wakes 和估计节省倍数 | queued_events、实际拉取次数、退避、投递尝试及队列分类 |
| 唤醒和告警可能共用令牌 | 唤醒用 PAGENT_WEBHOOK_TOKEN，告警用可选 PAGENT_ALERT_TOKEN，汇总用 PAGENT_OUTLET_TOKEN |
| aggregate 可直接 webhook | 先出新文件，获批后复核摘要和时间窗；输入须有 source、title、body |
| 无 ID 按部分字段生成 | 按整行生成，建议显式提供不可变事件 ID |

### 修复与新增

- 恢复时清除 stale 与已通知标记。断源复发可再次通知；每通道独立记录。
- 报警配置错误保留结构化监测结果。退避返回非零。401、403 立即登记源告警。
- 支持按接收人和规则筛选，按明确选择带公开摘要。补齐 CSV 布尔值与空 JSON 数组处理。
- 汇总拒绝坏行、编号冲突、过期数据与重定向。更新示例来源字段。
- 新增 workflow.py、离线样例、调度说明、八步验收、独立测试及个人学习许可。模板只在 assets 维护。

## 1.3.0

原附件基线。含哨兵、汇总、四份模板和十项测试。
