import asyncio
import json
import os
from pathlib import Path
from typing import Any

import aiohttp
from astrbot.api import star
from astrbot.api.star import register
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Image, Plain
from astrbot.core import logger
from astrbot.core.message.message_event_result import MessageChain


PLUGIN_DIR = Path(__file__).resolve().parent
CONFIG_PATH = PLUGIN_DIR / "config.json"

DEFAULT_CONFIG = {
    "check_interval_minutes": 1,
    "monitors": [],
}

DEFAULT_MONITORS_JSON = "[]"

TEXT = {
    "added": "\u5df2\u6dfb\u52a0",
    "updated": "\u5df2\u66f4\u65b0",
    "live": "\u76f4\u64ad\u4e2d",
    "offline": "\u672a\u5f00\u64ad",
    "current_chat": "\u5f53\u524d\u4f1a\u8bdd",
    "unknown_anchor": "\u672a\u77e5\u4e3b\u64ad",
    "untitled_room": "\u672a\u547d\u540d\u76f4\u64ad\u95f4",
    "on": "\u542f\u7528",
    "paused": "\u6682\u505c",
}


@register(
    "bilibili_live_monitor",
    "Codex",
    "Notify bound chats when a Bilibili live stream starts or ends.",
    "0.1.0",
)
class Main(star.Star):
    def __init__(self, context: star.Context, config: Any | None = None) -> None:
        self.context = context
        self.panel_config = config
        self._config_mtime: float | None = None
        self._panel_config_mtime: float | None = None
        self.config = self._load_config()
        self._task = asyncio.create_task(self._monitor_loop())

    def _load_config(self) -> dict[str, Any]:
        local_data = self._read_local_config()
        panel_data = self._read_panel_config()

        if self._panel_should_override(panel_data):
            cfg = self._merge_panel_config(panel_data, local_data)
            self._save_config(cfg)
            return cfg

        cfg = self._build_local_config(local_data)
        self._save_config(cfg)
        return cfg

    def _read_local_config(self) -> dict[str, Any]:
        if not CONFIG_PATH.exists():
            return {}

        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            logger.error(f"bilibili_live_monitor: config load failed: {e}")
            return {}

        if isinstance(data, dict):
            return data
        return {}

    def _read_panel_config(self) -> dict[str, Any]:
        if not isinstance(self.panel_config, dict):
            return {}
        return dict(self.panel_config)

    def _has_monitors(self, data: dict[str, Any]) -> bool:
        return bool(self._get_panel_monitors(data))

    def _panel_should_override(self, panel_data: dict[str, Any]) -> bool:
        if self._has_monitors(panel_data):
            return True
        return False

    def _build_local_config(self, data: dict[str, Any]) -> dict[str, Any]:
        cfg = DEFAULT_CONFIG.copy()
        if isinstance(data, dict):
            cfg.update(data)

        if isinstance(data, dict) and "check_interval_minutes" not in data:
            seconds = int(data.get("check_interval_seconds") or 60)
            cfg["check_interval_minutes"] = max(1, round(seconds / 60))

        if not isinstance(cfg.get("monitors"), list):
            cfg["monitors"] = []

        # Migrate the old single-room config into the multi-monitor format.
        if isinstance(data, dict) and data.get("room_id") and data.get("target_session"):
            old_monitor = {
                "room_id": str(data["room_id"]),
                "target_session": str(data["target_session"]),
                "enabled": bool(data.get("enabled", True)),
                "notify_at_all": bool(data.get("notify_at_all", False)),
                "last_live_status": data.get("last_live_status"),
                "last_live_key": data.get("last_live_key", ""),
            }
            if not self._find_monitor(cfg["monitors"], old_monitor["room_id"], old_monitor["target_session"]):
                cfg["monitors"].append(old_monitor)

        cfg.pop("enabled", None)
        cfg.pop("room_id", None)
        cfg.pop("target_session", None)
        cfg.pop("check_interval_seconds", None)
        cfg.pop("notify_at_all", None)
        cfg.pop("last_live_status", None)
        cfg.pop("last_live_key", None)
        cfg["check_interval_minutes"] = max(1, int(cfg.get("check_interval_minutes") or 1))
        cfg["monitors"] = self._normalize_monitors(cfg.get("monitors"))
        return cfg

    def _merge_panel_config(self, panel_data: dict[str, Any], local_data: dict[str, Any]) -> dict[str, Any]:
        local_cfg = self._build_local_config(local_data)
        state_by_key = {
            (str(monitor.get("room_id")), str(monitor.get("target_session"))): monitor
            for monitor in local_cfg.get("monitors", [])
        }
        cfg = DEFAULT_CONFIG.copy()
        cfg["check_interval_minutes"] = max(1, int(panel_data.get("check_interval_minutes") or 1))
        cfg["monitors"] = self._normalize_monitors(self._get_panel_monitors(panel_data))

        for monitor in cfg["monitors"]:
            state = state_by_key.get((str(monitor.get("room_id")), str(monitor.get("target_session"))))
            if not state:
                continue
            monitor["last_live_status"] = state.get("last_live_status")
            monitor["last_live_key"] = str(state.get("last_live_key") or "")
            monitor["last_live_cover"] = state.get("last_live_cover", "")
        return cfg

    def _save_config(self, cfg: dict[str, Any] | None = None) -> None:
        if cfg is None:
            cfg = self.config
        cfg["check_interval_minutes"] = max(1, int(cfg.get("check_interval_minutes") or 1))
        cfg["monitors"] = self._normalize_monitors(cfg.get("monitors"))
        tmp_path = CONFIG_PATH.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, CONFIG_PATH)
        self._config_mtime = CONFIG_PATH.stat().st_mtime
        self._save_panel_config(cfg)

    def _save_panel_config(self, cfg: dict[str, Any]) -> None:
        if not self.panel_config:
            return

        panel_payload = {
            "check_interval_minutes": max(1, int(cfg.get("check_interval_minutes") or 1)),
            "monitors_json": self._format_monitors_json(cfg.get("monitors")),
        }

        try:
            self.panel_config.save_config(panel_payload)
        except Exception as e:
            logger.warning(f"bilibili_live_monitor: panel config save failed: {e}")
            return

        panel_path = getattr(self.panel_config, "config_path", None)
        if panel_path:
            try:
                self._panel_config_mtime = Path(panel_path).stat().st_mtime
            except OSError:
                self._panel_config_mtime = None

    def _get_panel_monitors(self, data: dict[str, Any]) -> list[Any]:
        monitors_json = data.get("monitors_json")
        if isinstance(monitors_json, str) and monitors_json.strip():
            try:
                parsed = json.loads(monitors_json)
            except json.JSONDecodeError as e:
                logger.warning(f"bilibili_live_monitor: monitors_json parse failed: {e}")
                return []
            if isinstance(parsed, list):
                return parsed
            logger.warning("bilibili_live_monitor: monitors_json must be a JSON array")
            return []

        # Backward compatibility for the previous list[object] panel schema.
        if isinstance(data.get("monitors"), list):
            return data["monitors"]
        return []

    def _format_monitors_json(self, raw_monitors: Any) -> str:
        monitors = [
            {
                "room_id": str(monitor.get("room_id") or ""),
                "target_session": str(monitor.get("target_session") or ""),
                "enabled": self._to_bool(monitor.get("enabled", True), default=True),
                "notify_at_all": self._to_bool(monitor.get("notify_at_all", False), default=False),
            }
            for monitor in self._normalize_monitors(raw_monitors)
            if monitor.get("room_id") and monitor.get("target_session")
        ]
        return json.dumps(monitors, ensure_ascii=False, indent=2)

    def _normalize_monitors(self, raw_monitors: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_monitors, list):
            return []

        monitors: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for raw in raw_monitors:
            if not isinstance(raw, dict):
                continue

            room_id = str(raw.get("room_id") or "").strip()
            target_session = self._normalize_target_session(raw.get("target_session"))
            if not room_id or not target_session:
                continue

            key = (room_id, target_session)
            if key in seen:
                continue
            seen.add(key)

            last_live_status = raw.get("last_live_status")
            if last_live_status is not None:
                try:
                    last_live_status = int(last_live_status)
                except (TypeError, ValueError):
                    last_live_status = None

            monitors.append(
                {
                    "room_id": room_id,
                    "target_session": target_session,
                    "enabled": self._to_bool(raw.get("enabled", True), default=True),
                    "notify_at_all": self._to_bool(raw.get("notify_at_all", False), default=False),
                    "last_live_status": last_live_status,
                    "last_live_key": str(raw.get("last_live_key") or ""),
                    "last_live_cover": str(raw.get("last_live_cover") or ""),
                }
            )
        return monitors

    def _to_bool(self, value: Any, default: bool) -> bool:
        if isinstance(value, bool):
            return value
        if value is None:
            return default
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"1", "true", "yes", "on", "enable", "enabled"}:
                return True
            if normalized in {"0", "false", "no", "off", "disable", "disabled"}:
                return False
        return bool(value)

    def _normalize_target_session(self, value: Any) -> str:
        target_session = str(value or "").strip()
        if target_session.isdigit():
            return f"default:GroupMessage:{target_session}"
        return target_session

    def _reload_config_if_changed(self) -> None:
        changed = False
        try:
            mtime = CONFIG_PATH.stat().st_mtime
        except OSError:
            mtime = None
        if mtime is not None and self._config_mtime is not None and mtime > self._config_mtime:
            changed = True

        panel_path = getattr(self.panel_config, "config_path", None)
        if panel_path:
            try:
                panel_mtime = Path(panel_path).stat().st_mtime
            except OSError:
                panel_mtime = None
            if (
                panel_mtime is not None
                and self._panel_config_mtime is not None
                and panel_mtime > self._panel_config_mtime
            ):
                changed = True

        if changed:
            self.config = self._load_config()

    async def terminate(self) -> None:
        if getattr(self, "_task", None):
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("bili_live_bind")
    async def bind_room(self, event: AstrMessageEvent, room_id: str):
        """Bind a Bilibili room to the current chat."""
        room = await self._fetch_room(room_id)
        target_session = event.unified_msg_origin
        resolved_room_id = str(room["room_id"])
        monitor = self._find_monitor(self.config["monitors"], resolved_room_id, target_session)

        if monitor is None:
            monitor = {
                "room_id": resolved_room_id,
                "target_session": target_session,
                "enabled": True,
                "notify_at_all": False,
                "last_live_status": int(room["live_status"]),
                "last_live_key": room["live_key"],
            }
            self.config["monitors"].append(monitor)
            action = TEXT["added"]
        else:
            monitor.update(
                {
                    "enabled": True,
                    "last_live_status": int(room["live_status"]),
                    "last_live_key": room["live_key"],
                }
            )
            action = TEXT["updated"]

        monitor["last_live_cover"] = room.get("cover", "") if room["live_status"] == 1 else ""
        self._save_config()
        status = TEXT["live"] if room["live_status"] == 1 else TEXT["offline"]
        yield event.plain_result(
            f"B\u7ad9\u76f4\u64ad\u76d1\u63a7{action}\u3002\n"
            f"\u623f\u95f4\u53f7\uff1a{room['room_id']}\n"
            f"\u4e3b\u64ad\uff1a{room['uname']}\n"
            f"\u6807\u9898\uff1a{room['title']}\n"
            f"\u72b6\u6001\uff1a{status}\n"
            f"\u63a8\u9001\u76ee\u6807\uff1a{TEXT['current_chat']}\n"
            f"\u68c0\u67e5\u95f4\u9694\uff1a{self.config['check_interval_minutes']} \u5206\u949f"
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("bili_live_list")
    async def list_monitors(self, event: AstrMessageEvent):
        """List all Bilibili live monitors."""
        monitors = self.config.get("monitors") or []
        if not monitors:
            yield event.plain_result("\u5c1a\u672a\u6dfb\u52a0B\u7ad9\u76f4\u64ad\u76d1\u63a7\u3002\u8bf7\u5148\u53d1\u9001\uff1a/bili_live_bind \u623f\u95f4\u53f7")
            return

        lines = [f"B\u7ad9\u76f4\u64ad\u76d1\u63a7\u5217\u8868\uff1a\u5171 {len(monitors)} \u6761"]
        for idx, monitor in enumerate(monitors, 1):
            state = TEXT["on"] if monitor.get("enabled", True) else TEXT["paused"]
            current = TEXT["current_chat"] if monitor.get("target_session") == event.unified_msg_origin else monitor.get("target_session")
            lines.append(f"{idx}. \u623f\u95f4\u53f7={monitor.get('room_id')} \u76ee\u6807={current} \u72b6\u6001={state}")
        lines.append(f"\u68c0\u67e5\u95f4\u9694\uff1a{self.config.get('check_interval_minutes', 1)} \u5206\u949f")
        yield event.plain_result("\n".join(lines))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("bili_live_status")
    async def status(self, event: AstrMessageEvent, room_id: str | None = None):
        """Show monitor status for the current chat or a room."""
        monitors = self._matching_monitors(event.unified_msg_origin, room_id)
        if not monitors:
            yield event.plain_result("\u5f53\u524d\u4f1a\u8bdd\u6ca1\u6709\u5339\u914d\u7684\u76d1\u63a7\u3002\u8bf7\u53d1\u9001\uff1a/bili_live_bind \u623f\u95f4\u53f7")
            return

        lines = []
        for monitor in monitors:
            room = await self._fetch_room(str(monitor["room_id"]))
            status = TEXT["live"] if room["live_status"] == 1 else TEXT["offline"]
            state = TEXT["on"] if monitor.get("enabled", True) else TEXT["paused"]
            lines.append(
                f"\u623f\u95f4\u53f7\uff1a{room['room_id']}\uff08{state}\uff09\n"
                f"\u4e3b\u64ad\uff1a{room['uname']}\n"
                f"\u6807\u9898\uff1a{room['title']}\n"
                f"\u72b6\u6001\uff1a{status}"
            )
        yield event.plain_result("\n\n".join(lines))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("bili_live_test")
    async def test_notify(self, event: AstrMessageEvent, room_id: str | None = None):
        """Send test notifications for the current chat or a room."""
        monitors = self._matching_monitors(event.unified_msg_origin, room_id)
        if not monitors:
            yield event.plain_result("\u6ca1\u6709\u5339\u914d\u7684\u76d1\u63a7\u3002\u8bf7\u5148\u53d1\u9001\uff1a/bili_live_bind \u623f\u95f4\u53f7")
            return

        sent = 0
        for monitor in monitors:
            room = await self._fetch_room(str(monitor["room_id"]))
            if await self._send_notification(monitor, room, test=True):
                sent += 1
        yield event.plain_result(f"\u6d4b\u8bd5\u63a8\u9001\u5df2\u53d1\u9001\uff1a{sent}/{len(monitors)}")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("bili_live_remove")
    async def remove_monitor(self, event: AstrMessageEvent, room_id: str):
        """Remove the room monitor bound to the current chat."""
        before = len(self.config["monitors"])
        self.config["monitors"] = [
            monitor
            for monitor in self.config["monitors"]
            if not (
                str(monitor.get("room_id")) == str(room_id)
                and monitor.get("target_session") == event.unified_msg_origin
            )
        ]
        removed = before - len(self.config["monitors"])
        self._save_config()
        yield event.plain_result(f"\u5df2\u5220\u9664\u5f53\u524d\u4f1a\u8bdd\u7684\u76d1\u63a7\uff1a{removed} \u6761")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("bili_live_pause")
    async def pause(self, event: AstrMessageEvent, room_id: str | None = None):
        """Pause monitors in the current chat."""
        monitors = self._matching_monitors(event.unified_msg_origin, room_id)
        for monitor in monitors:
            monitor["enabled"] = False
        self._save_config()
        yield event.plain_result(f"\u5df2\u6682\u505c\u76d1\u63a7\uff1a{len(monitors)} \u6761")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("bili_live_resume")
    async def resume(self, event: AstrMessageEvent, room_id: str | None = None):
        """Resume monitors in the current chat."""
        monitors = self._matching_monitors(event.unified_msg_origin, room_id)
        for monitor in monitors:
            monitor["enabled"] = True
        self._save_config()
        yield event.plain_result(f"\u5df2\u6062\u590d\u76d1\u63a7\uff1a{len(monitors)} \u6761")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("bili_live_interval")
    async def set_interval(self, event: AstrMessageEvent, minutes: int):
        """Set global check interval in minutes."""
        minutes = max(1, int(minutes))
        self.config["check_interval_minutes"] = minutes
        self._save_config()
        yield event.plain_result(f"B\u7ad9\u76f4\u64ad\u68c0\u67e5\u95f4\u9694\u5df2\u8bbe\u7f6e\u4e3a {minutes} \u5206\u949f\u3002")

    async def _monitor_loop(self) -> None:
        await asyncio.sleep(8)
        while True:
            try:
                await self._check_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"bilibili_live_monitor: check failed: {e}")

            interval_minutes = int(self.config.get("check_interval_minutes") or 1)
            await asyncio.sleep(max(1, interval_minutes) * 60)

    async def _check_once(self) -> None:
        self._reload_config_if_changed()
        changed = False
        for monitor in list(self.config.get("monitors") or []):
            if not monitor.get("enabled", True):
                continue
            if not monitor.get("room_id") or not monitor.get("target_session"):
                continue

            try:
                room = await self._fetch_room(str(monitor["room_id"]))
            except Exception as e:
                logger.warning(f"bilibili_live_monitor: room {monitor['room_id']} check failed: {e}")
                continue

            current_status = room["live_status"]
            previous_status = monitor.get("last_live_status")
            last_cover = monitor.get("last_live_cover", "")
            is_live = current_status == 1
            was_live = previous_status == 1

            if previous_status is not None and was_live != is_live:
                if not is_live and not room.get("cover"):
                    room = {**room, "cover": last_cover}
                if not await self._send_notification(monitor, room, test=False):
                    continue

            cover = (room.get("cover") or last_cover) if is_live else ""
            if previous_status != current_status or cover != last_cover:
                changed = True
            monitor["last_live_status"] = current_status
            monitor["last_live_cover"] = cover
            if is_live or previous_status is None:
                monitor["last_live_key"] = room["live_key"]

        if changed:
            self._save_config()

    def _bilibili_headers(self, room_id: str) -> dict[str, str]:
        return {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36"
            ),
            "Referer": f"https://live.bilibili.com/{room_id}",
        }

    async def _resolve_room_id(self, room_id: str) -> str:
        candidate = str(room_id or "").strip()
        if not candidate:
            raise RuntimeError("Bilibili room id is empty")

        headers = self._bilibili_headers(candidate)
        room_init_payload: dict[str, Any] | None = None
        async with aiohttp.ClientSession(headers=headers) as session:
            room_init_url = "https://api.live.bilibili.com/room/v1/Room/room_init"
            async with session.get(room_init_url, params={"id": candidate}, timeout=15) as resp:
                room_init_payload = await resp.json(content_type=None)

        if room_init_payload.get("code") == 0 and isinstance(room_init_payload.get("data"), dict):
            resolved = room_init_payload["data"].get("room_id")
            if resolved:
                return str(resolved)

        uid_payload: dict[str, Any] | None = None
        async with aiohttp.ClientSession(headers=headers) as session:
            uid_url = "https://api.live.bilibili.com/room/v1/Room/getRoomInfoOld"
            async with session.get(uid_url, params={"mid": candidate}, timeout=15) as resp:
                uid_payload = await resp.json(content_type=None)

        if uid_payload.get("code") == 0 and isinstance(uid_payload.get("data"), dict):
            resolved = uid_payload["data"].get("roomid")
            if resolved:
                return str(resolved)

        raise RuntimeError(
            "Bilibili API error: "
            f"room_init={room_init_payload}; getRoomInfoOld={uid_payload}"
        )

    @staticmethod
    def _cover_url(data: dict[str, Any]) -> str:
        for field in ("user_cover", "cover", "keyframe"):
            url = data.get(field)
            if not isinstance(url, str):
                continue
            url = url.strip()
            if url.startswith("//"):
                url = "https:" + url
            if url.startswith(("https://", "http://")):
                return url
        return ""

    async def _fetch_room(self, room_id: str) -> dict[str, Any]:
        room_id = await self._resolve_room_id(room_id)
        url = "https://api.live.bilibili.com/room/v1/Room/get_info"
        headers = self._bilibili_headers(room_id)

        async with aiohttp.ClientSession(headers=headers) as session:
            async with session.get(url, params={"room_id": room_id}, timeout=15) as resp:
                payload = await resp.json(content_type=None)

        if payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
            raise RuntimeError(f"Bilibili API error: {payload}")

        data = payload["data"]
        if str(data.get("live_status")) not in {"0", "1", "2"}:
            raise RuntimeError("Bilibili API returned an invalid live_status")
        room_id_resolved = data.get("room_id") or room_id
        uname = data.get("uname") or TEXT["unknown_anchor"]

        try:
            anchor_url = "https://api.live.bilibili.com/live_user/v1/UserInfo/get_anchor_in_room"
            async with aiohttp.ClientSession(headers=headers) as session:
                async with session.get(anchor_url, params={"roomid": room_id_resolved}, timeout=15) as resp:
                    anchor_payload = await resp.json(content_type=None)
            anchor_info = ((anchor_payload.get("data") or {}).get("info") or {})
            uname = anchor_info.get("uname") or uname
        except Exception as e:
            logger.warning(f"bilibili_live_monitor: anchor info fetch failed: {e}")

        room = {
            "room_id": room_id_resolved,
            "short_id": data.get("short_id") or "",
            "title": data.get("title") or TEXT["untitled_room"],
            "uname": uname,
            "live_status": int(data["live_status"]),
            "cover": self._cover_url(data),
            "area_name": data.get("area_name") or "",
            "parent_area_name": data.get("parent_area_name") or "",
            "live_time": data.get("live_time") or "",
            "url": f"https://live.bilibili.com/{room_id_resolved}",
        }
        room["live_key"] = f"{room['room_id']}:{room['live_time']}:{room['title']}"
        return room

    async def _send_notification(self, monitor: dict[str, Any], room: dict[str, Any], test: bool) -> bool:
        if test:
            title = "[\u6d4b\u8bd5] B\u7ad9\u76f4\u64ad\u6d4b\u8bd5\u63d0\u9192"
        elif room["live_status"] == 1:
            title = "B\u7ad9\u5f00\u64ad\u63d0\u9192"
        else:
            title = "B\u7ad9\u4e0b\u64ad\u63d0\u9192"
        area = " / ".join(x for x in [room.get("parent_area_name"), room.get("area_name")] if x)
        lines = [
            title,
            f"\u4e3b\u64ad\uff1a{room['uname']}",
            f"\u6807\u9898\uff1a{room['title']}",
        ]
        if area:
            lines.append(f"\u5206\u533a\uff1a{area}")
        if room.get("live_time") and (test or room["live_status"] == 1):
            lines.append(f"\u5f00\u64ad\u65f6\u95f4\uff1a{room['live_time']}")
        lines.append(f"\u94fe\u63a5\uff1a{room['url']}")
        if monitor.get("notify_at_all"):
            lines.insert(0, "@\u5168\u4f53\u6210\u5458")

        target = str(monitor["target_session"])
        text = "\n".join(lines)
        cover = room.get("cover")
        if cover:
            try:
                message = MessageChain(chain=[Image.fromURL(cover), Plain(text)])
                if await self.context.send_message(target, message):
                    return True
            except Exception as e:
                logger.warning(
                    f"bilibili_live_monitor: failed to send cover for room "
                    f"{room['room_id']}, retrying with text only: {e}"
                )

        return await self.context.send_message(target, MessageChain(chain=[Plain(text)]))

    def _find_monitor(
        self,
        monitors: list[dict[str, Any]],
        room_id: str,
        target_session: str,
    ) -> dict[str, Any] | None:
        for monitor in monitors:
            if str(monitor.get("room_id")) == str(room_id) and monitor.get("target_session") == target_session:
                return monitor
        return None

    def _matching_monitors(self, current_session: str, room_id: str | None = None) -> list[dict[str, Any]]:
        matches = []
        for monitor in self.config.get("monitors") or []:
            if monitor.get("target_session") != current_session:
                continue
            if room_id is not None and str(monitor.get("room_id")) != str(room_id):
                continue
            matches.append(monitor)
        return matches
