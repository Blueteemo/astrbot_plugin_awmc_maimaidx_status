"""Standard-library tests; AstrBot API is stubbed, not an integration test."""
import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from datetime import datetime

for name in ('astrbot', 'astrbot.api', 'astrbot.api.event', 'astrbot.api.star'):
    sys.modules[name] = types.ModuleType(name)
sys.modules['astrbot.api.event'].filter = types.SimpleNamespace(command=lambda *a: lambda f:f)
sys.modules['astrbot.api.event'].AstrMessageEvent = object
class Star:
    def __init__(self, context): pass
sys.modules['astrbot.api.star'].Star = Star
sys.modules['astrbot.api.star'].Context = object
sys.modules['astrbot.api.star'].register = lambda *a: lambda f:f
sys.modules['astrbot.api'].AstrBotConfig = dict
sys.modules['astrbot.api'].logger = types.SimpleNamespace(error=lambda *a:None, info=lambda *a:None)
spec=importlib.util.spec_from_file_location('plugin', Path(__file__).parents[1]/'main.py')
plugin=importlib.util.module_from_spec(spec); spec.loader.exec_module(plugin)
class StatusTests(unittest.TestCase):
    def setUp(self): self.p=plugin.AwmcMaimaiStatusPlugin(None,{})
    def text(self, **data): return '\n'.join(self.p.format_status_blocks(data))
    def test_migrate_defaults(self):
        p=plugin.AwmcMaimaiStatusPlugin(None,{'base_url':'https://miku.milkawa.xyz/','screenshot_url':'https://status.awmc.cc/status/maimai-lite'})
        self.assertEqual(p.base_url,'https://mai.chongxi.us'); self.assertEqual(p.screenshot_url,p.base_url)
    def test_preserve_custom(self):
        p=plugin.AwmcMaimaiStatusPlugin(None,{'base_url':'https://example.org/','screenshot_url':'https://example.org/status'})
        self.assertEqual(p.base_url,'https://example.org'); self.assertEqual(p.screenshot_url,'https://example.org/status')
    def test_null_empty_and_non_string_urls(self):
        for value in (None, '', '   ', 0, False, [], {}):
            with self.subTest(value=value):
                p=plugin.AwmcMaimaiStatusPlugin(None,{'base_url':value,'screenshot_url':value})
                self.assertEqual(p.base_url,'https://mai.chongxi.us')
                self.assertEqual(p.screenshot_url,'https://mai.chongxi.us')

    def test_verdict_over_legacy(self):
        s=self.text(status='normal',verdict='recovering',services=[])
        self.assertIn('舞萌DX 服务器状态\n🟨恢复中',s)
    def test_all_states(self):
        for state, label in {'normal':'🟩正常','ok':'🟩正常','recovering':'🟨恢复中',
                             'degraded':'🟨性能下降','outage':'🟥宕机','down':'🟥宕机',
                             'maintenance':'🟦维护中','nodata':'⬜暂无数据'}.items():
            with self.subTest(state=state): self.assertEqual(self.p.status_label(state),label)
    def test_unknown_is_not_normal(self): self.assertEqual(self.p.status_label('new'),'⬜未知')
    def test_no_services(self): self.assertIn('暂无服务数据',self.text(services=[]))
    def test_nullable_fields(self):
        s=self.text(services=[None,{'name':'NET','state':'nodata','latency':None}],broadcast=None,reports=None)
        self.assertNotIn(' ms',s)
    def test_zero_latency(self): self.assertIn('（0 ms）',self.text(services=[{'latency':0}]))
    def test_invalid_latency(self):
        for value in (-1,True,float('nan'),float('inf'),'5'):
            self.assertNotIn(' ms',self.text(services=[{'latency':value}]))
    def test_only_positive_report_totals_are_shown(self):
        content = self.text(reports={'anomaly_count':2,'normal_count':0})
        self.assertIn('【近 1 小时玩家上报】\n异常 2 条，正常 0 条',content)
        self.assertNotIn('宕机次数',content)
        self.assertNotIn('玩家上报',self.text(reports={'anomaly_count':0,'normal_count':0}))
    def test_attribution_no_old_metrics(self):
        s=self.text(services=[])
        self.assertTrue(s.endswith('数据来源：isMaiDown by Chongxi'))
        self.assertNotIn('https://mai.chongxi.us', s)
        self.assertNotIn('可用率',s); self.assertNotIn('15分钟',s)
    def test_broadcast(self): self.assertIn('【公告】\n维护',self.text(broadcast={'msg':' 维护 '}))

class FetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_command_modes(self):
        class Event:
            def plain_result(self,text): return ('text',text)
            def image_result(self,path): return ('image',path)
            def chain_result(self,chain): return ('chain',chain)
            def get_self_id(self): return '12345'
        components=types.SimpleNamespace(
            Nodes=lambda **kw:kw, Node=lambda **kw:kw, Plain=lambda **kw:kw,
            Image=types.SimpleNamespace(fromBytes=lambda b:b))
        with patch.dict(sys.modules,{'astrbot.api.message_components':components}):
            for default,mode,wanted in [('text','','text'),('text','forward','chain'),('image','text','text'),('forward','image','chain')]:
                p=plugin.AwmcMaimaiStatusPlugin(None,{'output_mode':default})
                async def blocks(): return ['title','services','source']
                async def image(): return b'png'
                p.build_status_blocks=blocks; p._capture_image=AsyncMock(side_effect=image)
                results=[r async for r in p.maidx_status(Event(),mode)]
                self.assertEqual(results[-1][0],wanted)
                if mode == "image":
                    p._capture_image.assert_awaited_once()
                    self.assertEqual(results[-1], ("chain", [b"png"]))
                else:
                    p._capture_image.assert_not_awaited()
    async def test_image_failure_falls_back(self):
        class Event:
            def plain_result(self,text): return text
        p=plugin.AwmcMaimaiStatusPlugin(None,{})
        async def image(): return None
        async def blocks(): return ['text fallback']
        p._capture_image=AsyncMock(side_effect=image); p.build_status_blocks=blocks
        results=[r async for r in p.maidx_status(Event(),'image')]
        self.assertEqual(results[-1],'text fallback')
    async def test_http_and_schema(self):
        p=plugin.AwmcMaimaiStatusPlugin(None,{})
        for data, error in (({'services':[]},None), ({},ValueError),([],ValueError),({'services':None},ValueError)):
            p=plugin.AwmcMaimaiStatusPlugin(None,{})
            class Response:
                checked=False
                async def __aenter__(self): return self
                async def __aexit__(self,*a): pass
                def raise_for_status(self): self.checked=True
                async def json(self): return data
            response=Response()
            class Session:
                async def __aenter__(self): return self
                async def __aexit__(self,*a): pass
                def get(self,url,**kw):
                    assert url=='https://mai.chongxi.us/api/bot'
                    return response
            with patch.dict(sys.modules,{'aiohttp':types.SimpleNamespace(ClientSession=Session,ClientTimeout=lambda **kw:kw)}):
                if error:
                    with self.assertRaises(error): await p.fetch_status()
                else: self.assertEqual(await p.fetch_status(),data)
            self.assertTrue(response.checked)


class RobustnessTests(unittest.TestCase):
    def setUp(self): self.p = plugin.AwmcMaimaiStatusPlugin(None, {})
    def test_non_string_states(self):
        for state in (None, [], {}, 1, True):
            with self.subTest(state=state):
                self.assertEqual(self.p.status_label(state), "⬜未知")
                text = "\n".join(self.p.format_status_blocks({"verdict": state, "services": [{"state": state}]}))
                self.assertNotIn("🟩", text)
    def test_malformed_optional_fields(self):
        text = "\n".join(self.p.format_status_blocks({
            "verdict": "nodata", "timestamp": {}, "services": [None, [], {"name": {}, "key": [], "state": [], "duration_text": {}}],
            "reports": [], "broadcast": {"msg": []},
        }))
        self.assertIn("未知服务", text)
        self.assertNotIn("{}", text)
        self.assertNotIn("数据时间", text)
        self.assertNotIn("【公告】", text)
    def test_invalid_counts(self):
        for count in (-1, True, "3", 1.5, None):
            text = "\n".join(self.p.format_status_blocks({"reports": {"anomaly_count": count, "normal_count": 0}}))
            self.assertNotIn("玩家上报", text)
    def test_close_timestamps_only_show_data_time(self):
        received = datetime.fromisoformat("2026-12-10T05:27:47+08:00").timestamp()
        for supplied in ("2026-12-09T21:27:47Z", "2026-12-09T21:27:46Z", "2026-12-09T21:26:48Z"):
            with self.subTest(supplied=supplied):
                self.assertEqual(self.p._format_times(supplied, received),
                    f"数据时间：{self.p._source_time(supplied):%H:%M:%S} UTC+8")

    def test_sixty_second_boundary_shows_both_times(self):
        received = datetime.fromisoformat("2026-12-10T05:27:47+08:00").timestamp()
        self.assertEqual(self.p._format_times("2026-12-09T21:26:47Z", received),
            "数据时间：05:26:47 UTC+8\n获取时间：05:27:47 UTC+8")

    def test_stale_data_crosses_midnight_in_beijing(self):
        received = datetime.fromisoformat("2026-12-10T00:01:05+08:00").timestamp()
        self.assertEqual(self.p._format_times("2026-12-09T15:59:58+00:00", received),
            "数据时间：2026-12-09 23:59:58 UTC+8\n获取时间：2026-12-10 00:01:05 UTC+8")

    def test_close_data_crossing_midnight_keeps_its_date(self):
        received = datetime.fromisoformat("2026-12-10T00:00:05+08:00").timestamp()
        self.assertEqual(self.p._format_times("2026-12-09T15:59:58+00:00", received),
            "数据时间：2026-12-09 23:59:58 UTC+8")

    def test_no_timezone_does_not_guess(self):
        for raw in (None, "2026-12-10T05:27:47", "unknown", "0001-01-01T00:00:00+23:00"):
            with self.subTest(raw=raw):
                self.assertEqual(self.p._format_times(raw, 1000), "获取时间：08:16:40 UTC+8")

    def test_only_identical_maintenance_windows_are_collapsed(self):
        data = dict(verdict="maintenance", services=[
            {"name":"NET","state":"maintenance","duration_text":"维护窗口 4-7 点"},
            {"name":"会员","state":"maintenance","duration_text":"维护窗口 4-7 点"},
        ])
        s = "\n".join(self.p.format_status_blocks(data))
        self.assertIn("维护中（04:00 至 07:00）", s)
        self.assertNotIn("维护窗口 4-7 点", s)
        data["services"][1]["duration_text"] = "维护窗口 4-8 点"
        s = "\n".join(self.p.format_status_blocks(data))
        self.assertIn("维护窗口 4-7 点", s)
        self.assertIn("维护窗口 4-8 点", s)
        self.assertNotIn("04:00 至 07:00", s)

class CacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = plugin.AwmcMaimaiStatusPlugin(None, {})
        self.p._request_status = AsyncMock(return_value={"verdict": "normal", "services": [{"state": "ok"}]})
    async def test_hit_expiry_and_copy_isolation(self):
        with patch.object(plugin, "monotonic", return_value=100) as clock, patch.object(plugin.time, "time", return_value=1000):
            first = await self.p.fetch_status()
            first["services"][0]["state"] = "down"
            clock.return_value = 129.999
            second = await self.p.fetch_status()
            self.assertEqual(second["services"][0]["state"], "ok")
            self.assertEqual(self.p._request_status.await_count, 1)
            clock.return_value = 130
            await self.p.fetch_status()
            self.assertEqual(self.p._request_status.await_count, 2)
    async def test_concurrent_requests_coalesce(self):
        async def slow_request():
            await asyncio.sleep(0)
            return {"services": []}
        self.p._request_status.side_effect = slow_request
        await asyncio.gather(*(self.p.fetch_status() for _ in range(8)))
        self.assertEqual(self.p._request_status.await_count, 1)
    async def test_concurrent_failure_shared_then_retried(self):
        async def failing_request():
            await asyncio.sleep(0)
            raise TimeoutError("upstream")
        self.p._request_status.side_effect = failing_request
        results = await asyncio.gather(*(self.p.fetch_status() for _ in range(8)), return_exceptions=True)
        self.assertTrue(all(isinstance(r, TimeoutError) for r in results))
        self.assertEqual(self.p._request_status.await_count, 1)
        with self.assertRaises(TimeoutError): await self.p.fetch_status()
        self.assertEqual(self.p._request_status.await_count, 2)
    async def test_cancelled_waiter_does_not_cancel_shared_request(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def pending_request():
            started.set()
            await release.wait()
            return {"services": []}
        self.p._request_status.side_effect = pending_request
        first = asyncio.create_task(self.p.fetch_status())
        await started.wait()
        second = asyncio.create_task(self.p.fetch_status())
        await asyncio.sleep(0)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError): await first
        release.set()
        self.assertEqual(await second, {"services": []})
        self.assertEqual(self.p._request_status.await_count, 1)
    async def test_concurrent_image_failure_shared_then_retried(self):
        async def fail():
            await asyncio.sleep(0)
            return None
        self.p._capture_image = AsyncMock(side_effect=fail)
        with patch.object(plugin, "monotonic", return_value=100) as clock:
            self.assertEqual(await asyncio.gather(*(self.p.get_screenshot() for _ in range(4))), [None]*4)
            self.assertEqual(self.p._capture_image.await_count, 1)
            with self.assertRaises(plugin.ScreenshotCooldown):
                await self.p.get_screenshot()
            clock.return_value += plugin.SCREENSHOT_COOLDOWN_SECONDS
            self.assertIsNone(await self.p.get_screenshot())
            self.assertEqual(self.p._capture_image.await_count, 2)
    async def test_failure_does_not_cache_or_return_expired_data(self):
        with patch.object(plugin, "monotonic", return_value=100) as clock:
            await self.p.fetch_status()
            clock.return_value = 131
            self.p._request_status.side_effect = TimeoutError("timeout")
            for _ in range(2):
                with self.assertRaises(TimeoutError): await self.p.fetch_status()
            self.assertEqual(self.p._status_cached_at, 100)
            self.assertEqual(self.p._request_status.await_count, 3)
    async def test_cache_time_visible_and_stable(self):
        with patch.object(plugin.time, "time", return_value=1000):
            first = await self.p.build_status_blocks()
        with patch.object(plugin.time, "time", return_value=1010):
            second = await self.p.build_status_blocks()
        self.assertEqual(first, second)
        self.assertIn("获取时间：08:16:40 UTC+8", first)
    async def test_wall_clock_jump_does_not_expire_cache(self):
        with patch.object(plugin, "monotonic", return_value=100), patch.object(plugin.time, "time", side_effect=[1000, -100000]):
            await self.p.fetch_status()
            await self.p.fetch_status()
        self.assertEqual(self.p._request_status.await_count, 1)
    async def test_concurrent_screenshots_share_work_but_later_calls_are_fresh(self):
        async def capture():
            await asyncio.sleep(0)
            return b"png"
        self.p._capture_image = AsyncMock(side_effect=capture)
        with patch.object(plugin, "monotonic", return_value=100) as clock:
            self.assertEqual(await asyncio.gather(*(self.p.get_screenshot() for _ in range(4))), [b"png"]*4)
            self.assertEqual(self.p._capture_image.await_count, 1)
            self.assertIsNone(self.p._screenshot_task)
            clock.return_value = 109.1
            with self.assertRaises(plugin.ScreenshotCooldown) as err:
                await self.p.get_screenshot()
            self.assertEqual(err.exception.seconds, 1)
            self.assertEqual(self.p._capture_image.await_count, 1)
            clock.return_value = 110
            self.assertEqual(await self.p.get_screenshot(), b"png")
            self.assertEqual(self.p._capture_image.await_count, 2)

    async def test_success_has_one_progress_notice_then_image_and_no_caption(self):
        self.p._capture_image = AsyncMock(return_value=b"png")
        event = types.SimpleNamespace(plain_result=lambda t:("text",t),chain_result=lambda c:("chain",c))
        components = types.SimpleNamespace(Image=types.SimpleNamespace(fromBytes=lambda b:b))
        with patch.dict(sys.modules, {"astrbot.api.message_components":components}):
            result = [r async for r in self.p.maidx_status(event, "image")]
        self.assertEqual(result, [("text","正在获取截图，请稍候..."),("chain", [b"png"])])

    async def test_cooldown_only_reports_retry_and_neither_reuses_png_nor_starts_browser(self):
        self.p._capture_image = AsyncMock(return_value=b"first")
        event = types.SimpleNamespace(plain_result=lambda t: t)
        with patch.object(plugin, "monotonic", return_value=100):
            self.assertEqual(await self.p.get_screenshot(), b"first")
            result = [r async for r in self.p.maidx_status(event, "image")]
        self.assertEqual(result, ["截图请求太频繁，请 10 秒后再试"])
        self.p._capture_image.assert_awaited_once()

class FailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_errors_and_bad_json(self):
        for where, error in (("status", RuntimeError("HTTP 429")), ("json", ValueError("not JSON")), ("enter", TimeoutError("timeout"))):
            p = plugin.AwmcMaimaiStatusPlugin(None, {})
            class Response:
                async def __aenter__(self):
                    if where == "enter": raise error
                    return self
                async def __aexit__(self, *args): pass
                def raise_for_status(self):
                    if where == "status": raise error
                async def json(self): raise error
            class Session:
                async def __aenter__(self): return self
                async def __aexit__(self, *args): pass
                def get(self, *args, **kwargs): return Response()
            with patch.dict(sys.modules, {"aiohttp": types.SimpleNamespace(ClientSession=Session, ClientTimeout=lambda **kw:kw)}):
                with self.assertRaises(type(error)): await p.fetch_status()
            self.assertIsNone(p._status_cache)
    async def test_query_failure_not_reported_as_game_outage(self):
        p = plugin.AwmcMaimaiStatusPlugin(None, {})
        p.build_status_blocks = AsyncMock(side_effect=TimeoutError())
        event = types.SimpleNamespace(plain_result=lambda t:t)
        result = [r async for r in p.maidx_status(event, "text")]
        self.assertIn("查询失败", result[-1])
        self.assertNotIn("宕机", result[-1])
    async def test_browser_closed_on_navigation_error_and_fallback(self):
        p = plugin.AwmcMaimaiStatusPlugin(None, {})
        page = types.SimpleNamespace(add_init_script=AsyncMock(),set_viewport_size=AsyncMock(),goto=AsyncMock(side_effect=TimeoutError("navigation")))
        browser = types.SimpleNamespace(new_context=AsyncMock(return_value=types.SimpleNamespace(new_page=AsyncMock(return_value=page))),close=AsyncMock())
        pw = types.SimpleNamespace(chromium=types.SimpleNamespace(launch=AsyncMock(return_value=browser)))
        class Manager:
            async def __aenter__(self): return pw
            async def __aexit__(self, *args): pass
        p.build_status_blocks = AsyncMock(return_value=["source and status"])
        p.text_to_image = AsyncMock(return_value="https://example.org/image.png")
        with patch.dict(sys.modules,{"playwright.async_api":types.SimpleNamespace(async_playwright=Manager)}):
            result = await p.get_screenshot()
        browser.close.assert_awaited_once()
        self.assertIsNone(result)
        p.build_status_blocks.assert_not_awaited()
        p.text_to_image.assert_not_awaited()

class ImageSnapshotTests(unittest.IsolatedAsyncioTestCase):
    def browser(self, page):
        browser=types.SimpleNamespace(new_context=AsyncMock(return_value=types.SimpleNamespace(new_page=AsyncMock(return_value=page))),close=AsyncMock())
        pw=types.SimpleNamespace(chromium=types.SimpleNamespace(launch=AsyncMock(return_value=browser)))
        class Manager:
            async def __aenter__(self): return pw
            async def __aexit__(self,*args): pass
        return types.SimpleNamespace(async_playwright=Manager),browser
    def page(self):
        return types.SimpleNamespace(set_viewport_size=AsyncMock(),
            goto=AsyncMock(return_value=types.SimpleNamespace(status=200)), evaluate=AsyncMock(),
            get_by_role=lambda *a, **k: types.SimpleNamespace(first=types.SimpleNamespace(wait_for=AsyncMock())),
            wait_for_function=AsyncMock(),
            screenshot=AsyncMock(side_effect=[b'first image',b'second image']))
    async def test_custom_page_capture_does_not_require_default_live_badge(self):
        p=plugin.AwmcMaimaiStatusPlugin(None,{'screenshot_url':'https://example.org/status'})
        page=self.page()
        pw,browser=self.browser(page)
        with patch.dict(sys.modules,{'playwright.async_api':pw}), patch('builtins.open',side_effect=AssertionError('must not write screenshot')), patch.object(plugin,"monotonic",return_value=100) as clock:
            first=await p.get_screenshot()
            clock.return_value += plugin.SCREENSHOT_COOLDOWN_SECONDS
            second=await p.get_screenshot()
        page.wait_for_function.assert_not_awaited()
        self.assertEqual((first,second),(b'first image',b'second image'))
        self.assertEqual(browser.close.await_count,2)

    async def test_default_screenshot_waits_for_live_badge_even_with_options(self):
        for url in ("https://mai.chongxi.us", "https://mai.chongxi.us/?theme=dark#dashboard"):
            with self.subTest(url=url):
                p=plugin.AwmcMaimaiStatusPlugin(None,{"screenshot_url":url})
                page = self.page()
                pw,_=self.browser(page)
                with patch.dict(sys.modules,{'playwright.async_api':pw}):
                    screenshot=await p.get_screenshot()
                page.goto.assert_awaited_once_with(url, wait_until='domcontentloaded', timeout=15000)
                page.wait_for_function.assert_awaited_once()
                page.screenshot.assert_awaited_once_with(full_page=True, type='png', animations='disabled', timeout=10000)
                self.assertEqual(screenshot,b'first image')

    def test_dashboard_url_match_requires_the_default_origin_and_path(self):
        match=plugin.AwmcMaimaiStatusPlugin._is_default_dashboard
        self.assertTrue(match("https://MAI.CHONGXI.US:443/#status"))
        for url in ("https://mai.chongxi.us:444/", "https://mai.chongxi.us/help", "https://status.example.org/"):
            self.assertFalse(match(url))

    async def test_default_page_without_live_badge_does_not_send_a_picture(self):
        p=plugin.AwmcMaimaiStatusPlugin(None,{})
        page=self.page();page.wait_for_function.side_effect=TimeoutError()
        pw,browser=self.browser(page)
        p.build_status_blocks=AsyncMock(return_value=['isMaiDown status'])
        p.text_to_image=AsyncMock()
        with patch.dict(sys.modules,{'playwright.async_api':pw}):
            event = types.SimpleNamespace(plain_result=lambda t:t)
            results = [r async for r in p.maidx_status(event,'image')]
        self.assertEqual(results[-2:],['网页截图失败，下面是文字状态','isMaiDown status'])
        page.screenshot.assert_not_awaited()
        p.text_to_image.assert_not_awaited()
        browser.close.assert_awaited_once()

if __name__ == "__main__": unittest.main()
