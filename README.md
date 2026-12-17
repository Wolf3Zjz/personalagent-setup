# PersonalAgent 搭建 Skill

**2.1.0 · 简体中文 · Python 3.9+ · 运行时只用标准库**

> ⚠️ **先说清一个局限：同机 watch 发现不了整机停摆。** 哨兵和它的心跳检查跑在同一台机器上时，机器断电、休眠或系统崩了，两边一起沉默，不会有人报警。需要「机器死了也能知道」，必须另配宿主之外的看门狗（另一台机器、云端定时探活或独立通知通道）。装上它不等于有人在看。

把「帮我盯这件事」变成一套可交接的工作流。让普通脚本做高频检查，命中后再交给获准的接收端。先用一份模拟台账跑通全程，不需要 API Key。

> 照这个 skill，帮我搭一套 PersonalAgent。只盯分给 editor 的新阻塞单，五分钟检查一次。先在本地用样例跑，原文不外发。

从 [使用说明](personalagent-setup/使用说明.md) 开始。安装时复制整个 `personalagent-setup/`。也可直接将这个目录作为附件发给 PAgent。仓库根目录用于维护和测试。

## 快速验证

在仓库根目录执行，Windows 可用 py -3，Linux/macOS 可用 python3。

```bash
cd personalagent-setup
python scripts/sentinel.py --demo
python -m unittest discover -s scripts -p "test_*.py" -v
```

接着按[哨兵手册](personalagent-setup/references/sentinel.md)跑三轮离线试用。仅目标工单进入本地队列。

| 需要做什么 | 从这里开始 |
|---|---|
| 让 PAgent 盘点、提问并按八步搭建 | [技能入口](personalagent-setup/SKILL.md) |
| 从用户要求生成私有工作区 | [计划样例](personalagent-setup/assets/plan.example.json) · [工作区脚本](personalagent-setup/scripts/workflow.py) |
| 盯工单、资讯、内容、计算或晨报 | [五类工作流](personalagent-setup/references/workflows.md) |
| 盯 GitHub issue、RSS、需 token 的接口 | [只读适配器模板](personalagent-setup/references/adapters.md) |
| 设置定时器和停用 | [cron、systemd、Windows](personalagent-setup/references/scheduling.md) |
| 检查交付，升级旧版 | [验收清单](personalagent-setup/assets/验收清单.md) · [版本变化](CHANGELOG.md) |

## 使用边界

本项目提供配置指令、本地工作区生成、轮询、状态检查与摘要汇总。真实数据连接、独立主机、调度器、接收程序和消息平台由使用者的受授权环境提供。没有内置微信账号、云主机或现成的多租户台账服务。脚本不调用模型，接收端调用、主机与接口可能计费。

请把数据、日志、凭据和个人配置留在仓库之外。离线验证见 [验收记录](VALIDATION.md)。CI 在干净环境中运行标准库测试，不需要仓库密钥。

## 授权

© 2026 ZJackie。仅限个人非商业学习。**想在公司或团队里用、或任何商用与再分发，请先联系作者 ZJackie 取得授权**（经官方发布渠道或本仓库联系），详见 [LICENSE](LICENSE)。欢迎分享作者的官方发布链接。
