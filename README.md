# bilibili_live_monitor

AstrBot 的 Bilibili 开播、下播通知插件。

## 功能

- 监控一个或多个 Bilibili 直播间。
- 支持将不同直播间推送到不同 QQ 群、同一个 QQ 群或 QQ 私聊。
- 开播、下播提醒和 `/bili_live_test` 测试推送都会在同一条消息中发送封面、主播、标题、分区和直播链接。开播提醒还会显示可用的开播时间。
- 直播转为离线或轮播时发送一次下播提醒。首次检查只记录状态，持续离线或轮播不会重复提醒。下播时若接口没有返回图片，插件会使用本场直播最后获取的封面。
- 优先使用主播设置的封面，未设置时尝试使用直播画面预览图。没有可用图片时发送纯文字，图文发送报错时自动重试一次纯文字通知。
- 可视化管理面板（AstrBot 4.29+，插件详情页 →「直播监控」）：概览直播状态和最近推送，搜索、添加、暂停、删除绑定，下拉选择推送的群或好友，一键测试推送；检查间隔、下播通知、附带封面可直接切换；高级里仍可直接编辑绑定 JSON。面板支持「思索」：悬停后按住 G 讲解该板块，Ctrl/⌘+G 讲解整页，手机点“思索”再点板块。
- 运行状态（上次开播状态、推送记录）保存在 `data/plugin_data/bilibili_live_monitor/state.json`，插件更新不再丢失，不会重复推送。

- 推送可渲染成一张大字号图片卡片（封面、头像、主播、标题、分区、链接），9 个主题：Folia 深色、初音未来、B站粉、霓虹夜、樱花、喜羊羊、美羊羊、灰太狼、蜡笔小新；主题装饰均为插件自绘图形。每个主题可在面板上传一张自己的贴图（存放在 `data/plugin_data/bilibili_live_monitor/stickers/`，不随仓库分发）。首次运行会下载 Noto Sans SC 字体到 `plugin_data/.../fonts/`，下载失败时用系统中文字体。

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

推荐用插件页面「直播监控」。也可以在 AstrBot 插件配置里改：

- `check_interval_minutes`：检查间隔，单位分钟。
- `notify_offline`、`send_cover`：下播通知、附带封面开关。
- `monitors_json`：直播间绑定列表。通常建议先在群聊或私聊中用 `/bili_live_bind 直播间号` 自动生成，不需要手写。

## 注意

- 检查间隔越短，访问 Bilibili API 越频繁。一般 1-5 分钟即可。
- 如果目标是 QQ 私聊，请在私聊窗口里执行绑定命令。
- 如果目标是不同 QQ 群，请分别在对应群里执行绑定命令。

## 更新记录

- 0.4.1：卡片主题新增「随机切换」，每次推送随机选一个主题。
- 0.4.0：图片卡片推送 + 9 个主题 + 主题贴图上传；面板实时预览。
- 0.3.0：新增 Folia 风格插件面板（支持思索）、矢量 LOGO；新增下播通知、附带封面开关；状态文件移到 plugin_data；纯群号绑定改为补全成实际 QQ 平台 ID。
