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

## Windows · 任务计划程序（完整例子）

下面是一个可直接照抄的完整例子：每 5 分钟 poll、每 3 分钟 watch，错峰 1 分钟。先把路径换成你自己的：Python 用 `py -3 -c "import sys; print(sys.executable)"` 查到的实际 python.exe 绝对路径；脚本目录和私有工作区也用绝对路径。用管理员 PowerShell 执行一次即可注册两个任务（不需要管理员权限也能注册自己账户的任务，去掉 `-User` 的提权含义即可）。

```powershell
$Python  = "C:\Users\you\AppData\Local\Programs\Python\Python312\python.exe"
$Script  = "D:\Tools\personalagent-setup\scripts\workflow.py"
$HomeDir = "D:\Private\pa"
$LogDir  = "D:\Private\pa\logs"
New-Item -ItemType Directory -Force $LogDir | Out-Null

function Register-PA($Name, $Verb, $Minutes, $StartAt) {
  # cmd /c 包一层是为了把输出追加进日志；引号已按 schtasks/PowerShell 规则写好
  $Cmd = "`"$Python`" `"$Script`" $Verb --home `"$HomeDir`" >> `"$LogDir\$Verb.log`" 2>&1"
  $Action  = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/d /c $Cmd" `
               -WorkingDirectory "D:\Tools\personalagent-setup"
  $Trigger = New-ScheduledTaskTrigger -Once -At $StartAt `
               -RepetitionInterval (New-TimeSpan -Minutes $Minutes) `
               -RepetitionDuration (New-TimeSpan -Days 3650)
  $Settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
               -ExecutionTimeLimit (New-TimeSpan -Minutes 4) `
               -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
  Register-ScheduledTask -TaskName $Name -Action $Action -Trigger $Trigger `
    -Settings $Settings -Description "PersonalAgent $Verb" -Force | Out-Null
}

Register-PA "PA-Poll"  "poll"  5 "08:00"
Register-PA "PA-Watch" "watch" 3 "08:01"
```

注册后回读验证，不要只看「命令没报错」：

```powershell
Get-ScheduledTask -TaskName "PA-Poll","PA-Watch" | Select-Object TaskName, State
Start-ScheduledTask -TaskName "PA-Poll"          # 立即手动跑一轮
Start-Sleep -Seconds 20
Get-ScheduledTaskInfo -TaskName "PA-Poll" | Select-Object LastRunTime, LastTaskResult
Get-Content "D:\Private\pa\logs\poll.log" -Tail 5
```

`LastTaskResult` 为 0 才算成功；非零对照[哨兵手册](sentinel.md)的退出码表查。注意三件事：① 任务默认只在用户登录时运行，要注销后也跑，在任务属性里改「不管用户是否登录都要运行」并保存凭据；② 笔记本睡眠/合盖时任务不跑，醒来后 `StartWhenAvailable` 会补跑一轮，但补不回睡眠期间的事件窗口；③ 同机 watch 发现不了整机停摆（见 README 顶部警告），需要时另配宿主之外的看门狗。

停用与删除：

```powershell
Disable-ScheduledTask -TaskName "PA-Poll"
Disable-ScheduledTask -TaskName "PA-Watch"
# 确认不再需要后再删：
# Unregister-ScheduledTask -TaskName "PA-Poll" -Confirm:$false
# Unregister-ScheduledTask -TaskName "PA-Watch" -Confirm:$false
```

### Windows 批处理唤醒接收端（.bat）

`--wake-cmd-env` 支持 .bat/.cmd 接收端：哨兵会自动经 cmd.exe 运行，事件 JSON 仍从 stdin 传入。环境变量值为 JSON 参数数组，首项是 .bat 的绝对路径：

```powershell
$env:PA_WAKE = '["D:\\Private\\pa\\receiver.bat"]'
```

```bat
@echo off
rem receiver.bat -- 事件 JSON 在 stdin，先落盘再处理，退出 0 表示已接收
setlocal
set "STAMP=%DATE:~0,4%%DATE:~5,2%%DATE:~8,2%-%TIME:~0,2%%TIME:~3,2%%TIME:~6,2%"
set "STAMP=%STAMP: =0%"
more > "D:\Private\pa\inbox-%STAMP%-%RANDOM%.json"
exit /b 0
```

额外参数会作为 %1、%2 传入，参数里不要带引号或 `& | >` 等 cmd 元字符。接收端要自己按 event_id 去重（响应丢失可能重投）。

## 低频制作任务

平台具备定时模型能力时按用户时区设每日一次，例为每天 08:00（cron 表达式 `0 8 * * *`）。任务正文可用「读取获准的当日摘要，核对更新时间和缺失源，按晨报模板生成本地草稿，回读后记录路径与时间，未经本人确认不发送」。模板不能代替真实模型入口。若仅能执行脚本，可定时合并已有摘要，不得宣称已自动研判。
