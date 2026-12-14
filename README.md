# bilibili_live_monitor

AstrBot 的 Bilibili 直播开播通知插件。

## 功能

- 监控一个或多个 Bilibili 直播间。
- 支持将不同直播间推送到不同 QQ 群、同一个 QQ 群或 QQ 私聊。
- 检测到开播后发送中文通知，包含主播、标题、直播间号和链接。
- 支持 AstrBot 插件面板配置检查间隔和直播间绑定 JSON。

## 安装

把整个 `bilibili_live_monitor` 文件夹复制到 AstrBot 插件目录，例如：

```bash
/opt/astrbot/data/plugins/bilibili_live_monitor
```

然后重启 AstrBot，或在 AstrBot WebUI 插件管理中刷新/启用插件。

## 指令

```text
/bili_live_bind 直播间号
/bili_live_list
/bili_live_status [直播间号]
/bili_live_test [直播间号]
/bili_live_remove 直播间号
/bili_live_pause [直播间号]
/bili_live_resume [直播间号]
/bili_live_interval 分钟数
```

## 面板配置

在 AstrBot 插件面板进入 `bilibili_live_monitor -> 配置`：

- `check_interval_minutes`：检查间隔，单位分钟。
- `monitors_json`：直播间绑定列表。通常建议先在群聊或私聊中用 `/bili_live_bind 直播间号` 自动生成，不需要手写。

## 注意

- 检查间隔越短，访问 Bilibili API 越频繁。一般 1-5 分钟即可。
- 如果目标是 QQ 私聊，请在私聊窗口里执行绑定命令。
- 如果目标是不同 QQ 群，请分别在对应群里执行绑定命令。
