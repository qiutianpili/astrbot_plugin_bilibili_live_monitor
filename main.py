import asyncio
import base64
import random
import json
import os
import time
from pathlib import Path
from typing import Any

import aiohttp
from astrbot.api import star
from astrbot.api.star import register
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Image, Plain
from astrbot.core import logger
from astrbot.core.message.message_event_result import MessageChain

try:
    from . import card as _card
except Exception:  # loaded outside a package (tests)
    import sys as _sys

    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    import card as _card  # type: ignore[no-redef]

try:  # AstrBot >= 4.29: plugin views / web API helpers
    from astrbot.api.web import error_response as _web_error
    from astrbot.api.web import json_response as _web_json
    from astrbot.api.web import request as _web_request
except Exception:  # pragma: no cover - older AstrBot
    _web_error = None
    _web_json = None
    _web_request = None


PLUGIN_NAME = "bilibili_live_monitor"
PLUGIN_VERSION = "0.4.1"
PLUGIN_DIR = Path(__file__).resolve().parent
LEGACY_CONFIG_PATH = PLUGIN_DIR / "config.json"


def _state_dir() -> Path:
    """Runtime state lives outside the plugin folder so updates don't wipe it."""
    if PLUGIN_DIR.parent.name == "plugins":
        return PLUGIN_DIR.parent.parent / "plugin_data" / PLUGIN_NAME
    return PLUGIN_DIR / "data"


STATE_DIR = _state_dir()
CONFIG_PATH = STATE_DIR / "state.json"

DEFAULT_CONFIG = {
    "check_interval_minutes": 1,
    "notify_offline": True,
    "send_cover": True,
    "push_style": "card",
    "card_theme": "folia",
    "monitors": [],
}
OPTION_KEYS = ("notify_offline", "send_cover")
CHOICE_KEYS = {"push_style": ("card", "text"), "card_theme": tuple(_card.THEMES) + ("random",)}
FONT_DIR = STATE_DIR / "fonts"
CARD_DIR = STATE_DIR / "cards"
FONT_URL = "https://github.com/notofonts/noto-cjk/raw/main/Sans/SubsetOTF/SC/{}"
STICKER_DIR = STATE_DIR / "stickers"
_card.FONT_DIRS.append(FONT_DIR)
_card.STICKER_DIRS.append(STICKER_DIR)
LOG_LIMIT = 40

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
    PLUGIN_VERSION,
)
class Main(star.Star):
    def __init__(self, context: star.Context, config: Any | None = None) -> None:
        self.context = context
        self.panel_config = config
        self._config_mtime: float | None = None
        self._panel_config_mtime: float | None = None
        self._room_cache: dict[str, dict[str, Any]] = {}
        self._last_check_at: float | None = None
        self._next_check_at: float | None = None
        self._checking = False
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()
        self.config = self._load_config()
        self._register_page_apis()
        self._task = asyncio.create_task(self._monitor_loop())
        self._font_task = asyncio.create_task(self._ensure_fonts())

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
        path = CONFIG_PATH
        if not path.exists():
            if not LEGACY_CONFIG_PATH.exists():
                return {}
            path = LEGACY_CONFIG_PATH  # migrate pre-0.3 state from the plugin folder

        try:
            with path.open("r", encoding="utf-8-sig") as f:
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
        self._apply_options(cfg, data if isinstance(data, dict) else {})
        cfg["monitors"] = self._normalize_monitors(cfg.get("monitors"))
        if isinstance(data, dict) and isinstance(data.get("log"), list):
            cfg["log"] = data["log"][-LOG_LIMIT:]
        return cfg

    def _apply_options(self, cfg: dict[str, Any], src: dict[str, Any]) -> None:
        for key in OPTION_KEYS:
            cfg[key] = self._to_bool(src.get(key, cfg.get(key, DEFAULT_CONFIG[key])), default=DEFAULT_CONFIG[key])
        for key, allowed in CHOICE_KEYS.items():
            value = str(src.get(key, cfg.get(key, DEFAULT_CONFIG[key])) or "").strip()
            cfg[key] = value if value in allowed else DEFAULT_CONFIG[key]

    def _merge_panel_config(self, panel_data: dict[str, Any], local_data: dict[str, Any]) -> dict[str, Any]:
        local_cfg = self._build_local_config(local_data)
        state_by_key = {
            (str(monitor.get("room_id")), str(monitor.get("target_session"))): monitor
            for monitor in local_cfg.get("monitors", [])
        }
        cfg = DEFAULT_CONFIG.copy()
        cfg["check_interval_minutes"] = max(1, int(panel_data.get("check_interval_minutes") or 1))
        self._apply_options(cfg, panel_data)
        cfg["monitors"] = self._normalize_monitors(self._get_panel_monitors(panel_data))
        cfg["log"] = list(local_cfg.get("log") or [])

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
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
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
        for key in OPTION_KEYS:
            panel_payload[key] = self._to_bool(cfg.get(key, DEFAULT_CONFIG[key]), default=DEFAULT_CONFIG[key])
        for key in CHOICE_KEYS:
            panel_payload[key] = cfg.get(key, DEFAULT_CONFIG[key])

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
            return f"{self._qq_platform_id()}:GroupMessage:{target_session}"
        return target_session

    def _qq_platform(self) -> Any:
        try:
            for inst in self.context.platform_manager.platform_insts:
                meta = inst.meta()
                if str(getattr(meta, "name", "")) == "aiocqhttp":
                    return inst
        except Exception:
            pass
        return None

    def _qq_platform_id(self) -> str:
        inst = self._qq_platform()
        if inst is not None:
            try:
                return str(inst.meta().id or "aiocqhttp")
            except Exception:
                pass
        return "aiocqhttp"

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

    async def _ensure_fonts(self) -> None:
        """Download Noto Sans SC (Bold/Black/Medium) once for the image cards."""
        try:
            FONT_DIR.mkdir(parents=True, exist_ok=True)
            async with aiohttp.ClientSession() as session:
                for name in _card.FONT_FILES.values():
                    path = FONT_DIR / name
                    if path.exists() and path.stat().st_size > 1_000_000:
                        continue
                    async with session.get(FONT_URL.format(name), timeout=aiohttp.ClientTimeout(total=180)) as resp:
                        if resp.status != 200:
                            raise RuntimeError(f"HTTP {resp.status}")
                        data = await resp.read()
                    tmp = path.with_suffix(".part")
                    tmp.write_bytes(data)
                    os.replace(tmp, path)
                    _card._font_cache.clear()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"bilibili_live_monitor: font download failed, cards use system fonts: {e}")

    async def terminate(self) -> None:
        if getattr(self, "_font_task", None) and not self._font_task.done():
            self._font_task.cancel()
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
            ok = await self._send_notification(monitor, room, test=True)
            self._log_event("test", monitor, room, ok)
            if ok:
                sent += 1
        self._save_config()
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
            delay = max(1, interval_minutes) * 60
            self._next_check_at = time.time() + delay
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _check_once(self) -> None:
        self._reload_config_if_changed()
        async with self._lock:
            self._checking = True
            try:
                await self._check_monitors()
            finally:
                self._checking = False
                self._last_check_at = time.time()

    async def _check_monitors(self) -> None:
        changed = False
        rooms: dict[str, dict[str, Any] | Exception] = {}
        for monitor in list(self.config.get("monitors") or []):
            if not monitor.get("enabled", True):
                continue
            if not monitor.get("room_id") or not monitor.get("target_session"):
                continue

            room_key = str(monitor["room_id"])
            if room_key not in rooms:
                try:
                    rooms[room_key] = await self._fetch_room(room_key)
                except Exception as e:
                    rooms[room_key] = e
                    self._cache_room_error(room_key, e)
                    logger.warning(f"bilibili_live_monitor: room {monitor['room_id']} check failed: {e}")
            room = rooms[room_key]
            if isinstance(room, Exception):
                continue

            current_status = room["live_status"]
            previous_status = monitor.get("last_live_status")
            last_cover = monitor.get("last_live_cover", "")
            is_live = current_status == 1
            was_live = previous_status == 1

            if previous_status is not None and was_live != is_live:
                if not is_live and not room.get("cover"):
                    room = {**room, "cover": last_cover}
                if is_live or self.config.get("notify_offline", True):
                    ok = await self._send_notification(monitor, room, test=False)
                    self._log_event("live" if is_live else "offline", monitor, room, ok)
                    changed = True
                    if not ok:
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
        face = ""

        try:
            anchor_url = "https://api.live.bilibili.com/live_user/v1/UserInfo/get_anchor_in_room"
            async with aiohttp.ClientSession(headers=headers) as session:
                async with session.get(anchor_url, params={"roomid": room_id_resolved}, timeout=15) as resp:
                    anchor_payload = await resp.json(content_type=None)
            anchor_info = ((anchor_payload.get("data") or {}).get("info") or {})
            uname = anchor_info.get("uname") or uname
            face = anchor_info.get("face") or ""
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
        room["uid"] = data.get("uid") or ""
        room["face"] = face.replace("http://", "https://") if isinstance(face, str) else ""
        cached = {**room, "checked_at": time.time(), "error": ""}
        self._room_cache[str(room_id_resolved)] = cached
        if str(room_id) != str(room_id_resolved):
            self._room_cache[str(room_id)] = cached
        return room

    def _cache_room_error(self, room_id: str, error: Exception) -> None:
        cached = dict(self._room_cache.get(str(room_id)) or {"room_id": room_id})
        cached["error"] = str(error)[:200]
        cached["checked_at"] = time.time()
        self._room_cache[str(room_id)] = cached

    def _log_event(self, kind: str, monitor: dict[str, Any], room: dict[str, Any], ok: bool) -> None:
        log = self.config.setdefault("log", [])
        log.append(
            {
                "at": int(time.time()),
                "kind": kind,
                "room_id": str(room.get("room_id") or monitor.get("room_id")),
                "uname": room.get("uname") or "",
                "title": room.get("title") or "",
                "target": str(monitor.get("target_session") or ""),
                "ok": bool(ok),
            }
        )
        del log[:-LOG_LIMIT]

    async def _download(self, url: str, referer: str) -> bytes | None:
        if not url or not url.startswith(("http://", "https://")):
            return None
        try:
            headers = {"User-Agent": self._bilibili_headers("")["User-Agent"], "Referer": referer}
            async with aiohttp.ClientSession(headers=headers) as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.read()
            return data if len(data) < 15_000_000 else None
        except Exception:
            return None

    async def _render_card(self, room: dict[str, Any], kind: str, theme: str | None = None, at_all: bool = False) -> bytes:
        referer = f"https://live.bilibili.com/{room.get('room_id')}"
        cover_url = room.get("cover") if self.config.get("send_cover", True) else ""
        cover, face = await asyncio.gather(self._download(str(cover_url or ""), referer), self._download(str(room.get("face") or ""), referer))
        theme = theme or self.config.get("card_theme") or DEFAULT_CONFIG["card_theme"]
        if theme == "random":
            theme = random.choice(list(_card.THEMES))
        self._last_theme = theme
        return await asyncio.to_thread(_card.render_card, room, kind, theme, cover, face, at_all)

    async def _send_card(self, monitor: dict[str, Any], room: dict[str, Any], kind: str) -> bool:
        data = await self._render_card(room, kind, at_all=bool(monitor.get("notify_at_all")))
        CARD_DIR.mkdir(parents=True, exist_ok=True)
        path = CARD_DIR / f"{room['room_id']}-{kind}-{int(time.time())}.jpg"
        path.write_bytes(data)
        for old in sorted(CARD_DIR.glob("*.jpg"), key=lambda p: p.stat().st_mtime)[:-20]:
            try:
                old.unlink()
            except OSError:
                pass
        verb = {"live": "\u5f00\u64ad\u4e86", "offline": "\u4e0b\u64ad\u4e86", "test": "\u6d4b\u8bd5\u63a8\u9001"}.get(kind, "")
        caption = f"{room['uname']} {verb}\uff1a{room['url']}"
        if monitor.get("notify_at_all"):
            caption = "@\u5168\u4f53\u6210\u5458 " + caption
        chain = [Image.fromFileSystem(str(path)), Plain(caption)]
        return bool(await self.context.send_message(str(monitor["target_session"]), MessageChain(chain=chain)))

    async def _send_notification(self, monitor: dict[str, Any], room: dict[str, Any], test: bool) -> bool:
        if self.config.get("push_style", "card") == "card":
            kind = "test" if test else ("live" if room["live_status"] == 1 else "offline")
            try:
                if await self._send_card(monitor, room, kind):
                    return True
            except Exception as e:
                logger.warning(f"bilibili_live_monitor: card push failed for room {room.get('room_id')}, falling back to text: {e}")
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
        cover = room.get("cover") if self.config.get("send_cover", True) else ""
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

    # ------------------------------------------------------------------
    # Plugin page (views/live-monitor) web API
    # ------------------------------------------------------------------
    def _register_page_apis(self) -> None:
        register_api = getattr(self.context, "register_web_api", None)
        if not callable(register_api) or _web_json is None:
            return
        routes = (
            ("state", self._page_state, ["GET"], "Live monitor state"),
            ("save", self._page_save, ["POST"], "Save live monitor settings"),
            ("check", self._page_check, ["POST"], "Check every room now"),
            ("room", self._page_room, ["GET"], "Look up a Bilibili live room"),
            ("targets", self._page_targets, ["GET"], "QQ groups and friends to push to"),
            ("test", self._page_test, ["POST"], "Send a test notification"),
            ("preview", self._page_preview, ["GET"], "Render a card preview"),
            ("sticker/<theme>", self._page_sticker_upload, ["POST"], "Upload a sticker for a card theme"),
            ("sticker-delete", self._page_sticker_delete, ["POST"], "Remove a card theme sticker"),
        )
        for route, handler, methods, desc in routes:
            try:
                register_api(f"/{PLUGIN_NAME}/{route}", handler, methods, desc)
            except Exception as e:
                logger.warning(f"bilibili_live_monitor: register web api {route} failed: {e}")

    @staticmethod
    def _ok(payload: Any) -> Any:
        return _web_json(payload)

    @staticmethod
    def _fail(message: str, status: int = 400) -> Any:
        if _web_error is not None:
            try:
                return _web_error(message, status_code=status)
            except TypeError:
                return _web_error(message)
        return _web_json({"status": "error", "message": message})

    @staticmethod
    async def _payload() -> dict[str, Any]:
        if _web_request is None:
            return {}
        try:
            data = await _web_request.json(default={})
        except TypeError:
            data = await _web_request.json()
        except Exception:
            data = {}
        return data if isinstance(data, dict) else {}

    def _public_room(self, room_id: str) -> dict[str, Any] | None:
        room = self._room_cache.get(str(room_id))
        if not room:
            return None
        keys = ("room_id", "short_id", "uid", "title", "uname", "live_status", "cover", "area_name",
                "parent_area_name", "live_time", "url", "checked_at", "error", "face")
        return {k: room.get(k) for k in keys if k in room}

    def _state_view(self) -> dict[str, Any]:
        monitors = []
        for m in self.config.get("monitors") or []:
            monitors.append(
                {
                    "room_id": str(m.get("room_id")),
                    "target_session": str(m.get("target_session")),
                    "enabled": bool(m.get("enabled", True)),
                    "notify_at_all": bool(m.get("notify_at_all", False)),
                    "last_live_status": m.get("last_live_status"),
                }
            )
        rooms = {}
        for m in monitors:
            room = self._public_room(m["room_id"])
            if room:
                rooms[m["room_id"]] = room
        return {
            "version": PLUGIN_VERSION,
            "check_interval_minutes": int(self.config.get("check_interval_minutes") or 1),
            "notify_offline": bool(self.config.get("notify_offline", True)),
            "send_cover": bool(self.config.get("send_cover", True)),
            "push_style": self.config.get("push_style", "card"),
            "card_theme": self.config.get("card_theme", "folia"),
            "themes": _card.theme_options() + [{"id": "random", "label": "\u968f\u673a\u5207\u6362"}],
            "stickers": [k for k in _card.THEMES if _card.sticker_path(k)],
            "monitors": monitors,
            "rooms": rooms,
            "log": list(reversed(self.config.get("log") or []))[:LOG_LIMIT],
            "last_check_at": self._last_check_at,
            "next_check_at": self._next_check_at,
            "checking": self._checking,
            "qq_platform_id": self._qq_platform_id(),
            "now": time.time(),
        }

    async def _page_state(self) -> Any:
        self._reload_config_if_changed()
        missing = [m for m in self.config.get("monitors") or [] if str(m.get("room_id")) not in self._room_cache]
        if missing:
            await self._refresh_rooms([str(m.get("room_id")) for m in missing])
        return self._ok(self._state_view())

    async def _refresh_rooms(self, room_ids: list[str]) -> None:
        unique = list(dict.fromkeys(r for r in room_ids if r))

        async def one(rid: str) -> None:
            try:
                await self._fetch_room(rid)
            except Exception as e:
                self._cache_room_error(rid, e)

        if unique:
            await asyncio.gather(*(one(r) for r in unique[:30]))

    async def _page_save(self) -> Any:
        data = await self._payload()
        raw = data.get("monitors")
        if not isinstance(raw, list):
            return self._fail("monitors 必须是列表")
        try:
            interval = int(data.get("check_interval_minutes") or self.config.get("check_interval_minutes") or 1)
        except (TypeError, ValueError):
            return self._fail("检查间隔必须是整数")
        if interval < 1 or interval > 1440:
            return self._fail("检查间隔需在 1 到 1440 分钟之间")

        state_by_key = {
            (str(m.get("room_id")), str(m.get("target_session"))): m for m in self.config.get("monitors") or []
        }
        cleaned = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            room_id = str(item.get("room_id") or "").strip()
            target = self._normalize_target_session(item.get("target_session"))
            if not room_id.isdigit():
                return self._fail(f"直播间号无效：{room_id or '(空)'}")
            if not target or target.count(":") < 2:
                return self._fail(f"直播间 {room_id} 的推送目标无效")
            entry = {
                "room_id": room_id,
                "target_session": target,
                "enabled": self._to_bool(item.get("enabled", True), default=True),
                "notify_at_all": self._to_bool(item.get("notify_at_all", False), default=False),
            }
            old = state_by_key.get((room_id, target))
            if old:
                for key in ("last_live_status", "last_live_key", "last_live_cover"):
                    entry[key] = old.get(key)
            cleaned.append(entry)

        old_interval = int(self.config.get("check_interval_minutes") or 1)
        self.config["check_interval_minutes"] = interval
        self._apply_options(self.config, data)
        self.config["monitors"] = cleaned
        self._save_config()
        if interval != old_interval:
            self._wake.set()
        await self._refresh_rooms([m["room_id"] for m in cleaned if m["room_id"] not in self._room_cache])
        return self._ok(self._state_view())

    async def _page_check(self) -> Any:
        if self._lock.locked():
            return self._ok(self._state_view())
        try:
            await self._check_once()
        except Exception as e:
            logger.error(f"bilibili_live_monitor: manual check failed: {e}")
        disabled = [str(m.get("room_id")) for m in self.config.get("monitors") or [] if not m.get("enabled", True)]
        await self._refresh_rooms(disabled)
        return self._ok(self._state_view())

    async def _page_room(self) -> Any:
        room_id = ""
        if _web_request is not None:
            try:
                room_id = str(_web_request.query.get("room_id", "") or "").strip()
            except Exception:
                room_id = ""
        if not room_id.isdigit():
            return self._fail("请输入数字直播间号或主播 UID")
        try:
            room = await self._fetch_room(room_id)
        except Exception as e:
            return self._fail(f"没有找到这个直播间：{str(e)[:120]}")
        return self._ok({"room": self._public_room(str(room["room_id"]))})

    async def _page_targets(self) -> Any:
        inst = self._qq_platform()
        groups: list[dict[str, Any]] = []
        friends: list[dict[str, Any]] = []
        error = ""
        if inst is None:
            error = "没有找到 QQ（aiocqhttp）平台"
        else:
            try:
                api = inst.get_client().api
                for g in await api.call_action("get_group_list") or []:
                    groups.append({"id": str(g.get("group_id")), "name": g.get("group_name") or "", "members": g.get("member_count")})
                try:
                    for f in await api.call_action("get_friend_list") or []:
                        friends.append({"id": str(f.get("user_id")), "name": f.get("remark") or f.get("nickname") or ""})
                except Exception:
                    pass
            except Exception as e:
                error = f"读取群列表失败：{str(e)[:120]}"
        return self._ok({"platform_id": self._qq_platform_id(), "groups": groups, "friends": friends, "error": error})

    async def _page_test(self) -> Any:
        data = await self._payload()
        room_id = str(data.get("room_id") or "").strip()
        target = self._normalize_target_session(data.get("target_session"))
        if not room_id.isdigit() or not target:
            return self._fail("缺少直播间号或推送目标")
        monitor = self._find_monitor(self.config.get("monitors") or [], room_id, target) or {
            "room_id": room_id,
            "target_session": target,
            "notify_at_all": self._to_bool(data.get("notify_at_all", False), default=False),
        }
        try:
            room = await self._fetch_room(room_id)
            ok = await self._send_notification(monitor, room, test=True)
        except Exception as e:
            return self._fail(f"测试推送失败：{str(e)[:120]}")
        self._log_event("test", monitor, room, ok)
        self._save_config()
        if not ok:
            return self._fail("消息没有发出去，检查机器人是否在线、是否在这个群里")
        return self._ok({"sent": True, "state": self._state_view()})

    async def _page_preview(self) -> Any:
        query = getattr(_web_request, "query", None)
        get = (lambda k, d="": str(query.get(k, d) or d)) if query is not None else (lambda k, d="": d)
        theme = get("theme", self.config.get("card_theme", "folia"))
        kind = get("kind", "live")
        if kind not in ("live", "offline", "test"):
            kind = "live"
        room_id = get("room_id")
        if not room_id:
            monitors = self.config.get("monitors") or []
            room_id = str(monitors[0]["room_id"]) if monitors else ""
        room = dict(self._room_cache.get(room_id) or {})
        if not room.get("title") and room_id:
            try:
                room = dict(await self._fetch_room(room_id))
            except Exception:
                room = {}
        if not room.get("title"):
            room = {"room_id": room_id or "0", "uname": "\u4e3b\u64ad\u540d\u5b57", "title": "\u8fd9\u91cc\u662f\u76f4\u64ad\u6807\u9898\uff0c\u5b57\u53f7\u5f88\u5927", "live_status": 1, "area_name": "\u5206\u533a", "parent_area_name": "", "live_time": "", "url": "https://live.bilibili.com/", "cover": "", "face": ""}
        room["live_status"] = 1 if kind == "live" else (0 if kind == "offline" else room.get("live_status", 0))
        try:
            data = await self._render_card(room, kind, theme=theme)
        except Exception as e:
            return self._fail(f"\u6e32\u67d3\u5931\u8d25\uff1a{str(e)[:120]}")
        used = getattr(self, "_last_theme", theme)
        return self._ok({"image": "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii"), "theme": used, "theme_label": _card.THEMES.get(used, {}).get("label", used), "random": theme == "random", "good_font": _card.has_good_font()})

    async def _page_sticker_upload(self, theme: str) -> Any:
        if theme not in _card.THEMES:
            return self._fail("\u6ca1\u6709\u8fd9\u4e2a\u4e3b\u9898")
        try:
            files = await _web_request.files()
            upload = files.get("file")
            if upload is None:
                return self._fail("\u6ca1\u6536\u5230\u56fe\u7247")
            STICKER_DIR.mkdir(parents=True, exist_ok=True)
            tmp = STICKER_DIR / f"{theme}.upload"
            await upload.save(tmp, max_bytes=10 * 1024 * 1024)

            def convert() -> None:
                from PIL import Image as _PILImage

                with _PILImage.open(tmp) as im:
                    im = im.convert("RGBA")
                    im.thumbnail((600, 600))
                    im.save(STICKER_DIR / f"{theme}.png", "PNG", optimize=True)

            await asyncio.to_thread(convert)
            tmp.unlink(missing_ok=True)
        except Exception as e:
            return self._fail(f"\u8d34\u56fe\u4fdd\u5b58\u5931\u8d25\uff1a{str(e)[:120]}")
        return self._ok({"ok": True, "state": self._state_view()})

    async def _page_sticker_delete(self) -> Any:
        data = await self._payload()
        theme = str(data.get("theme") or "")
        path = STICKER_DIR / f"{theme}.png"
        if theme in _card.THEMES and path.exists():
            path.unlink()
        return self._ok({"ok": True, "state": self._state_view()})
