---
name: lark-personal-inbox
description: 配置个人飞书待办助手，将本人选中的消息或事项链接确认后写入个人多维表格，支持查重、查询、本人私聊调用 Codex 执行和完成。
---

# 个人待办 quick setup

Python 3.9+、lark-cli、一个自己的飞书自建应用和一张私人多维表格即可。进程在自己的 Mac 或 Linux 前台运行，仅接受指定用户的文字指令；群里触发时也只私聊本人。记录待办使用文本截取。需要执行任务时，监听进程在本机调用已登录的 Codex CLI，并将结果私聊回本人。

## 一次性准备

1. 使用自己的 CLI profile 配好自建应用，开启机器人和长连接事件，订阅 `im.message.receive_v1` 并发布。开通接收单聊、读取群内 @机器人 消息、以机器人身份发送消息的权限，以及该私人表的记录查询、新增和更新权限。按 CLI 返回的缺失 scope 补齐。若希望从群里触发，把机器人加进目标群；若无权读取被回复的原消息，改用手填标题和链接。无需开启读取全部群消息。
2. 在个人云空间新建多维表格，建一张专用数据表，三个字段均为**文本**：主字段「标题」、另两个字段「来源」「状态」。将该应用加入表的协作者并给予记录编辑权限。查看表 URL：`/base/<base_token>?table=<table_id>`。使用这个应用身份对应的个人 open_id，其他应用下的 open_id 不能混用；可以在开发者后台调试事件，或按下列命令查看自己发给机器人的第一条事件的 sender_id。
3. 在同一终端填入自己的值并启动。安装 Skill 的用户在安装器显示的源仓目录执行。此脚本也可直接独立运行。

```bash
export INBOX_PROFILE='你的个人应用配置名'
lark-cli event consume im.message.receive_v1 --profile "$INBOX_PROFILE" --as bot --max-events 1 --jq '.sender_id'
export INBOX_OWNER='你在该应用下的 open_id'
export INBOX_BASE='个人 Base token'
export INBOX_TABLE='个人 table ID'
mkdir -p "$HOME/personal-inbox-work"
export INBOX_CODEX_WORKDIR="$HOME/personal-inbox-work"
python3 skills/lark-personal-inbox/inbox.py
```

终端显示事件监听 ready 后开始收消息。每张表只启动一个监听进程；Ctrl+C 停止。离线期间的指令请重新发送。确认草稿存于本机用户目录 `~/.local/state/lark-personal-inbox/`，已确认待办存于自己的表。

## 跑通一条任务

- 私聊发送 `记待办 核对示例说明 https://example.org/review/1`。也可在话题中回复一条含单个 HTTPS 链接的文字消息，@机器人并写「记待办」。助手只取被选中的消息；若有多个链接，改用显式命令选择。
- 查看私聊草稿，核对标题和链接，然后回复 `确认 <草稿编号>`。标题不合适时用显式命令重新拟一条。只有确认才写表；相同链接（精确匹配，包括已完成记录）返回已有记录号。
- 私聊发送 `我的待办`，取得待处理记录号。要让 Agent 做事，直接发 `执行 <记录号> 把以下三项整理成检查清单：备份、核验、回退`。监听进程串行调用 Codex，最多等待三分钟，结果私聊返回；相同事件重新投递会复用已保存结果。
- 核对结果后发送 `完成 <记录号>`，再查一次，确认该项已退出待处理列表。
- 若写入或回执中断，可重发确认；助手再次按来源链接查重。权限错误请核对应用身份和表协作权限。

这一版保存用户选定的标题和链接。使用前检查链接与标题是否含敏感内容，尤其避免带访问凭证的 URL。


## Codex 执行环境

在运行监听器的账号下安装并登录支持 `exec --ignore-user-config --ephemeral --output-last-message` 的 Codex CLI，用 `codex login status` 核对。调用使用默认模型服务、只读沙箱和指定目录；提示词包含任务标题及本人指令。需要处理文件时，先将允许读取的材料放入该目录，再在指令中指定文件名。举例：`执行 <记录号> 阅读 notes.txt，整理三个下一步`。任务来源链接不会自动下载。

使用已批准的模型账号与数据。只读沙箱限制写入，主机读取边界由操作系统权限决定；建议在独立低权限账号运行，目录内只放本次任务材料。任务结果也会保存在本机 SQLite 中。本示例支持整理、计算、分析和只读评审；修改代码、发布和写入外部系统需要另外设计授权。
