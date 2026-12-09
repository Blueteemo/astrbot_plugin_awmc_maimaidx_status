import asyncio
import copy
from math import ceil
from urllib.parse import urlsplit
import re
import time
from time import monotonic
from datetime import datetime, timedelta, timezone
from typing import Optional, NamedTuple

from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star, register
from astrbot.api import AstrBotConfig, logger


DEFAULT_PAGE = "https://mai.chongxi.us"
SCREENSHOT_COOLDOWN_SECONDS = 10
ATTRIBUTION = "数据来源：isMaiDown by Chongxi"
BEIJING = timezone(timedelta(hours=8))


class ScreenshotCooldown(Exception):
    def __init__(self, seconds: int):
        self.seconds = seconds
        super().__init__(seconds)


class StatusSnapshot(NamedTuple):
    data: dict
    fetched_at: float


class AwmcMaimaiStatusPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.base_url = self.display_text(config.get("base_url"), "https://mai.chongxi.us").rstrip("/")
        # Migrate only known old defaults; preserve explicitly configured proxies.
        if self.base_url in {"https://miku.milkawa.xyz", "https://status.awmc.cc"}:
            self.base_url = "https://mai.chongxi.us"
        self.output_mode = config.get("output_mode", "text")
        self.screenshot_url = self.display_text(config.get("screenshot_url"), "https://mai.chongxi.us")
        if self.screenshot_url.rstrip("/") in {
            "https://status.awmc.cc/status/maimai-lite",
            "https://status.awmc.cc/status/maimai",
        }:
            self.screenshot_url = "https://mai.chongxi.us"

        self._screenshot_task: Optional[asyncio.Task] = None
        self._next_screenshot_at: Optional[float] = None
        self._status_cache: Optional[StatusSnapshot] = None
        self._status_cached_at = 0.0
        self._status_cache_seconds = 30
        self._status_task: Optional[asyncio.Task] = None

    @staticmethod
    def status_label(state: object) -> str:
        if not isinstance(state, str):
            return "⬜未知"
        return {
            "normal": "🟩正常", "ok": "🟩正常",
            "recovering": "🟨恢复中", "degraded": "🟨性能下降",
            "outage": "🟥宕机", "down": "🟥宕机",
            "maintenance": "🟦维护中", "nodata": "⬜暂无数据",
        }.get(state, "⬜未知")

    @staticmethod
    def _consume_task_exception(task: asyncio.Task) -> None:
        # Retrieve errors even when all waiting commands have been cancelled.
        if not task.cancelled():
            task.exception()

    async def fetch_status(self) -> dict:
        return copy.deepcopy((await self._fetch_status_snapshot()).data)

    async def _fetch_status_snapshot(self) -> StatusSnapshot:
        if self._status_cache is not None and (
            monotonic() - self._status_cached_at < self._status_cache_seconds
        ):
            return self._status_cache
        # Concurrent callers share success or failure, without caching failures.
        if self._status_task is None or self._status_task.done():
            self._status_task = asyncio.create_task(self._refresh_status())
            self._status_task.add_done_callback(self._consume_task_exception)
        return await asyncio.shield(self._status_task)

    async def _refresh_status(self) -> StatusSnapshot:
        data = await self._request_status()
        self._status_cache = StatusSnapshot(copy.deepcopy(data), time.time())
        self._status_cached_at = monotonic()
        return self._status_cache

    async def _request_status(self) -> dict:
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{self.base_url}/api/bot", timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
        if not isinstance(data, dict) or not isinstance(data.get("services"), list):
            raise ValueError("isMaiDown 响应缺少 services 列表")
        return data

    @staticmethod
    def display_text(value: object, default: str = "") -> str:
        return value.strip() if isinstance(value, str) and value.strip() else default

    @staticmethod
    def _source_time(value: object) -> Optional[datetime]:
        if isinstance(value, str):
            try:
                dt = datetime.fromisoformat(value.strip())
                if dt.tzinfo is not None:
                    return dt.astimezone(BEIJING)
            except (ValueError, OverflowError):
                pass
        return None

    @classmethod
    def _format_times(cls, source: object, fetched_at: float) -> str:
        data_time = cls._source_time(source)
        fetched = datetime.fromtimestamp(fetched_at, BEIJING)
        if data_time is None:
            return f"获取时间：{fetched:%H:%M:%S} UTC+8"
        show_both = abs((fetched - data_time).total_seconds()) >= 60
        fmt = "%Y-%m-%d %H:%M:%S" if data_time.date() != fetched.date() else "%H:%M:%S"
        lines = [f"数据时间：{data_time.strftime(fmt)} UTC+8"]
        if show_both:
            lines.append(f"获取时间：{fetched.strftime(fmt)} UTC+8")
        return "\n".join(lines)

    @staticmethod
    def _maintenance_window(verdict: object, services: list) -> Optional[tuple]:
        if verdict != "maintenance" or len(services) < 2 or any(
            service.get("state") != "maintenance" for service in services
        ):
            return None
        notes = {AwmcMaimaiStatusPlugin.display_text(s.get("duration_text")) for s in services}
        if len(notes) != 1:
            return None
        note = next(iter(notes))
        match = re.fullmatch(r"维护窗口 (\d{1,2})-(\d{1,2}) 点", note or "")
        if not match:
            return None
        start, end = map(int, match.groups())
        if not (0 <= start <= 23 and 0 <= end <= 24):
            return None
        return note, f"（{start:02d}:00 至 {end:02d}:00）"

    def format_status_blocks(self, data: dict, fetched_at: Optional[float] = None) -> list:
        # verdict is authoritative; the legacy status can say normal while recovering.
        verdict = data.get("verdict", "nodata")
        services = data.get("services")
        services = [s for s in services if isinstance(s, dict)] if isinstance(services, list) else []
        maintenance = self._maintenance_window(verdict, services)
        headline = self.status_label(verdict) + (maintenance[1] if maintenance else "")
        blocks = [f"舞萌DX 服务器状态\n{headline}"]
        service_lines = ["【服务状态】"]
        for service in services:
            name = self.display_text(service.get("name")) or self.display_text(service.get("key"), "未知服务")
            line = f"{name}：{self.status_label(service.get('state'))}"
            latency = service.get("latency")
            if isinstance(latency, (int, float)) and not isinstance(latency, bool) and 0 <= latency < float('inf'):
                line += f"（{latency} ms）"
            service_lines.append(line)
            duration = self.display_text(service.get("duration_text"))
            if duration and not (maintenance and duration == maintenance[0]):
                service_lines.append(f"  {duration}")
        if len(service_lines) == 1:
            service_lines.append("暂无服务数据")
        blocks.append("\n".join(service_lines))
        reports = data.get("reports")
        if isinstance(reports, dict):
            counts = [reports.get("anomaly_count"), reports.get("normal_count")]
            if all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in counts) and any(counts):
                blocks.append(f"【近 1 小时玩家上报】\n异常 {counts[0]} 条，正常 {counts[1]} 条")
        broadcast = data.get("broadcast")
        if isinstance(broadcast, dict) and isinstance(broadcast.get("msg"), str) and broadcast["msg"].strip():
            blocks.append("【公告】\n" + broadcast["msg"].strip())
        if fetched_at is not None:
            blocks.append(self._format_times(data.get("timestamp"), fetched_at))
        blocks.append(ATTRIBUTION)
        return blocks

    async def build_status_blocks(self) -> list:
        snapshot = await self._fetch_status_snapshot()
        return self.format_status_blocks(snapshot.data, snapshot.fetched_at)

    @staticmethod
    def _is_default_dashboard(url: str) -> bool:
        try:
            parts = urlsplit(url)
            return (
                parts.scheme == "https"
                and parts.hostname == urlsplit(DEFAULT_PAGE).hostname
                and parts.port in (None, 443)
                and parts.username is None
                and parts.path in ("", "/")
            )
        except ValueError:
            return False

    def _finish_screenshot(self, task: asyncio.Task) -> None:
        self._consume_task_exception(task)
        if self._screenshot_task is task:
            self._next_screenshot_at = monotonic() + SCREENSHOT_COOLDOWN_SECONDS
            self._screenshot_task = None

    def _start_screenshot(self) -> asyncio.Task:
        task = self._screenshot_task
        if task is not None:
            if not task.done():
                return task
            self._finish_screenshot(task)
        if self._next_screenshot_at is not None:
            remaining = self._next_screenshot_at - monotonic()
            if remaining > 0:
                raise ScreenshotCooldown(ceil(remaining))
        task = asyncio.create_task(self._capture_image())
        self._screenshot_task = task
        task.add_done_callback(self._finish_screenshot)
        return task

    async def get_screenshot(self) -> Optional[bytes]:
        """并发查询共享任务，冷却后重新截图，不复用旧图。"""
        return await asyncio.shield(self._start_screenshot())

    async def _capture_image(self) -> Optional[bytes]:
        try:
            # 使用 playwright 直接截图外部网页
            from playwright.async_api import async_playwright

            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=[
                        '--font-render-hinting=none',
                        '--disable-font-subpixel-positioning',
                    ]
                )
                try:
                    context = await browser.new_context(
                        locale='zh-CN',
                    )
                    page = await context.new_page()

                    await page.set_viewport_size({"width": 1280, "height": 800})
                    response = await page.goto(
                        self.screenshot_url, wait_until="domcontentloaded", timeout=15000
                    )
                    if response is None or not 200 <= response.status < 400:
                        raise RuntimeError("状态页未能加载")

                    if self._is_default_dashboard(self.screenshot_url):
                        # 数据和图表异步就绪；实时连接不必等到全站网络空闲。
                        await page.get_by_role(
                            "heading", name="服务器状态", exact=True
                        ).first.wait_for(state="visible", timeout=8000)
                        await page.wait_for_function(
                            """() => Array.from(document.querySelectorAll('span, p, div'))
                                .some((node) => node.innerText?.trim().startsWith('数据更新于')
                                    && node.getClientRects().length > 0)""",
                            timeout=10000,
                        )
                    await page.evaluate(
                        "Promise.race([document.fonts.ready, new Promise(r => setTimeout(r, 1500))])"
                    )
                    screenshot_bytes = await page.screenshot(
                        full_page=True, type="png", animations="disabled", timeout=10000
                    )

                finally:
                    await browser.close()

            return screenshot_bytes

        except Exception as e:
            logger.error(f"Playwright 截图失败: {e}")
            return None

    @filter.command("mais")
    async def maidx_status(self, event: AstrMessageEvent, mode: str = ""):
        '''查询舞萌DX服务器状态
用法:
  /mais        - 文本模式查询状态
  /mais forward - 合并转发模式（仅QQ支持）
  /mais image  - 截图模式
'''
        # 处理模式参数
        use_forward = (mode == "forward") or (self.output_mode == "forward" and mode != "text" and mode != "image")
        use_image = (mode == "image") or (self.output_mode == "image" and mode != "text" and mode != "forward")

        try:
            # 图片模式
            if use_image:
                try:
                    screenshot_task = self._start_screenshot()
                except ScreenshotCooldown as e:
                    yield event.plain_result(f"截图请求太频繁，请 {e.seconds} 秒后再试")
                    return
                yield event.plain_result("正在获取截图，请稍候...")
                screenshot = await asyncio.shield(screenshot_task)
                if screenshot:
                    from astrbot.api.message_components import Image
                    yield event.chain_result([Image.fromBytes(screenshot)])
                else:
                    yield event.plain_result("网页截图失败，下面是文字状态")
                    # 失败时回退到文本
                    group_blocks = await self.build_status_blocks()
                    yield event.plain_result("\n\n".join(group_blocks))
                return

            # 获取文本数据
            group_blocks = await self.build_status_blocks()

            if use_forward and len(group_blocks) > 1:
                # 合并转发模式（仅 OneBot v11 支持）
                # 使用 Nodes 组件包装多个 Node
                from astrbot.api.message_components import Nodes, Node, Plain

                # 获取机器人信息
                self_id = event.get_self_id() or "10000"
                self_name = "舞萌DX状态"

                # 创建所有 Node
                forward_nodes = []
                for block in group_blocks:
                    node = Node(
                        uin=int(self_id) if self_id.isdigit() else 10000,
                        name=self_name,
                        content=[Plain(text=block)]
                    )
                    forward_nodes.append(node)

                # 用 Nodes 包装（注意是复数 Nodes，不是 Forward）
                nodes_msg = Nodes(nodes=forward_nodes)
                yield event.chain_result([nodes_msg])
            else:
                # 纯文本模式
                full_text = "\n\n".join(group_blocks)
                yield event.plain_result(full_text)

        except Exception as e:
            logger.error(f"舞萌DX 状态查询失败: {e}")
            yield event.plain_result("舞萌DX 状态查询失败，请稍后重试或联系管理员检查 isMaiDown 服务。")


@register("astrbot_plugin_awmc_maimaidx_status", "Blueteemo", "舞萌DX 服务器状态查询", "1.1.0")
def register_plugin(context: Context, config: AstrBotConfig):
    return AwmcMaimaiStatusPlugin(context, config)
