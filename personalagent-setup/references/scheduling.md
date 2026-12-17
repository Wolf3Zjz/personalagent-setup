# 调度与停用

先确认允许常驻、时间、时区、专用账户和路径。先手动 poll 建基线并检查 watch，再选下面一种调度方式。示例用本地工作流，每 5 分钟拉取、每 3 分钟检查，过期阈值 900 秒。按自己的计划同时修改。使用已验证的绝对路径。日志需轮转并监控非零退出，正式使用再配[独立通知](sentinel.md)。同机检查覆盖不了整机断电。

## Linux 或 macOS · cron

在获准账户的 crontab 中增加两行。先确认 cron 守护程序运行、账户可读脚本、可写私有工作区。时间以调度器所在时区为准。

```cron
*/5 * * * * /usr/bin/python3 /opt/personalagent-setup/scripts/workflow.py poll --home /srv/pa >> /srv/pa/logs/poll.log 2>&1
1,4,7,10,13,16,19,22,25,28,31,34,37,40,43,46,49,52,55,58 * * * * /usr/bin/python3 /opt/personalagent-setup/scripts/workflow.py watch --home /srv/pa >> /srv/pa/logs/watch.log 2>&1
```

用 crontab -l 核对，关窗后检查两份日志及 stats。停用时只注释本任务两行。

## Linux · systemd 用户计时器

将下面两个文件保存在 ~/.config/systemd/user/，先确认用户管理器在注销后仍运行。下列模板供 poll 和 watch 共用。每个实例相对上次启动计时。

```ini
# pa@.service
[Unit]
Description=PersonalAgent %i
[Service]
Type=oneshot
UMask=0077
TimeoutStartSec=90
ExecStart=/usr/bin/python3 /opt/personalagent-setup/scripts/workflow.py %i --home /srv/pa
```

```ini
# pa@.timer
[Unit]
Description=PersonalAgent timer %i
[Timer]
OnActiveSec=20s
OnUnitActiveSec=5min
AccuracySec=5s
[Install]
WantedBy=timers.target
```

给 pa@watch.timer 单独添加覆盖文件 pa@watch.timer.d/override.conf 以错峰。

```ini
[Timer]
OnActiveSec=
OnActiveSec=80s
OnUnitActiveSec=3min
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now pa@poll.timer pa@watch.timer
systemctl --user list-timers
journalctl --user -u pa@poll.service -u pa@watch.service -n 20
```

停用用 `systemctl --user disable --now pa@poll.timer pa@watch.timer`，确认当前服务已结束。若改用较慢的外部接收端，按最坏单轮时长另定超时。

## Windows · 任务计划程序

用“创建任务”分别建 PA-Poll 与 PA-Watch。选择获准账户。程序填实际 python.exe 路径（可用 `py -3 -c "import sys; print(sys.executable)"` 查询）。起始目录填 D:\Tools\personalagent-setup。示例参数如下。

| 名称 | 参数 | 触发器 |
|---|---|---|
| PA-Poll | `"D:\Tools\personalagent-setup\scripts\workflow.py" poll --home "D:\Private\pa"` | 一次，08:00 起每 5 分钟，无限期 |
| PA-Watch | `"D:\Tools\personalagent-setup\scripts\workflow.py" watch --home "D:\Private\pa"` | 一次，08:01 起每 3 分钟，无限期 |

启用历史记录，已有实例时不启动新实例。核对睡眠、电池、注销时是否可运行。回读任务历史、上次运行结果及 stats。停用示例在 PowerShell 逐条执行 `Disable-ScheduledTask -TaskName 'PA-Poll'` 和 `Disable-ScheduledTask -TaskName 'PA-Watch'`，先核对名称归属。

## 低频制作任务

平台具备定时模型能力时按用户时区设每日一次，例为每天 08:00（cron 表达式 `0 8 * * *`）。任务正文可用「读取获准的当日摘要，核对更新时间和缺失源，按晨报模板生成本地草稿，回读后记录路径与时间，未经本人确认不发送」。模板不能代替真实模型入口。若仅能执行脚本，可定时合并已有摘要，不得宣称已自动研判。
