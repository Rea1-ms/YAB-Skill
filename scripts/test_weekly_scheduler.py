"""Run with the YAB checkout on PYTHONPATH. No listener, user profiles or devices."""
import asyncio
import contextlib
import io
import json
import threading
import time
import unittest
from collections import Counter, deque
from functools import partialmethod
from itertools import product
from pathlib import Path
from unittest.mock import patch

import weekly_scheduler as weekly

from server.app import register_topics
from server.hub import Hub
from server.service import BaasService

TARGET = "sample"
DEVICE = "192.0.2.1:5555"
ON = {"running": True, "current": "暂无任务", "waiting": [], "button": "停止"}


class FakeTask:
    def __init__(self, wire):
        self.wire = wire
        self.finished = threading.Event()
        self.ready = threading.Event()

    def init_all_data(self):
        if self.wire.modern:
            self.device_signal.emit(self.wire.restore_device)
        self.wire.hub.log(TARGET, 1, weekly.INIT)
        self.wire.hub.log(TARGET, 1, f"Device connected: {DEVICE}")
        return True

    def send(self, action):
        if action == "stop":
            self.wire.service._on_button(TARGET, "启动")
            if not self.wire.closing:
                self.finished.set()
        elif action == "start":
            self.wire.service._on_button(TARGET, "停止")
            self.ready.set()
            self.finished.wait(10)


class Wire:
    """Exercise real Hub.handle, register_topics, service stop/start and worker cleanup."""
    def __init__(self):
        self.hub = hub = Hub()
        self.out = deque()
        self.calls = []
        self.controls = []
        self.identity = False
        self.modern = False
        self.restore_device = DEVICE
        self.real = self.closing = False
        self.frames = []
        self.pushes = []
        self.reply_first = False
        self.fault = ""
        self.refresh = 0
        self.hook = lambda _: None
        self.loop = asyncio.new_event_loop()
        hub.connect(self)
        hub.push = self.push
        self.cfg = {"name": "同名", "adbIP": "192.0.2.1", "adbPort": "5555", "server": "国际服",
                    "then": "关闭游戏", "pyroxene": {"time": time.time() - 12}, "secret": "DO-NOT-LOG"}
        self.other = dict(self.cfg, adbIP="192.0.2.2")
        self.events = [{"enabled": True, "next_tick": time.time() + 3600, "event_name": "日常"}]
        with patch("server.plugins.manager.PluginManager"):
            self.service = service = BaasService(hub)
        service.ocr_ready = True
        service._create_thread = lambda d: FakeTask(self)
        service.webui_get = dict

        def scan():
            return [{"dir": d, "name": cfg["name"]} for d, cfg in ((TARGET, self.cfg), ("other", self.other))]

        self.scan_files = patch("server.service.scan_configs", side_effect=scan)
        self.scan_files.start()
        service.provide_config_arg = lambda d: (self.cfg if d == TARGET else self.other).copy()
        service.provide_event_config = lambda d: self.events
        register_topics(hub, service)
        hub.register_provider("Meta", lambda _: {"version": "test", "ocr_ready": True})
        self.run(hub.subscribe(self, "Meta"))
        self.run(hub.subscribe(self, "ConfigScan"))
        service.start(TARGET)
        service.threads[TARGET].ready.wait(1)
        self.idle()
        self.pushes.clear()

    def real_queue(self):
        del self.hub.push
        self.hub.set_loop(self.loop)
        self.real = True

    def idle(self):
        self.service.states[TARGET] = ON.copy()
        self.hub.log_cache[TARGET] = deque(
            [{"m": m, "t": time.time() - 20 + i, "l": 1}
             for i, m in enumerate([weekly.INIT, f"Device connected: {DEVICE}", weekly.START,
                                    "Scheduler : {", weekly.RETURN,
                                    "-- YAB Close Game --", "Close Current App"])], maxlen=500)

    def finish(self):
        if TARGET in self.service.threads:
            self.service.threads[TARGET].finished.set()
        self.service.workers[TARGET].join(1)

    def close(self):
        self.scan_files.stop()
        self.finish()
        self.loop.run_until_complete(self.loop.shutdown_default_executor())
        self.loop.close()

    def run(self, coro):
        self.loop.run_until_complete(coro)

    def push(self, topic, op, value):
        self.pushes.append(json.dumps({"t": topic, "o": op, "v": value}))

    async def send_text(self, text):
        self.frames.append(json.loads(text))
        self.out.append(text)

    def send(self, text):
        msg = json.loads(text)
        if msg["t"] == "ConfigScan":
            self.refresh += 1
            self.hook(self.refresh)
        control = msg["o"] == "rpc" and msg["t"].startswith("State:")
        if control:
            action = msg["f"]
            assert msg["t"] == "State:sample"
            expected = self.service.get_state(TARGET).get("run_id")
            assert msg["v"] == ({"run_id": expected} if self.identity else {})
            self.calls.append(action)
            self.controls.append((msg["t"], action))
            if self.fault == "reject-" + action:
                self.out.append(json.dumps({"t": msg["t"], "i": msg["i"], "e": "error", "r": None}))
                return
        self.run(self.hub.handle(self, msg))
        if control:
            if action == "stop" and not self.closing:
                self.service.workers[TARGET].join(1)
            elif action == "start" and TARGET in self.service.threads:
                self.service.threads[TARGET].ready.wait(1)
            if self.fault == "disconnect-" + action:
                raise ConnectionError
            if self.real:
                self.run(asyncio.sleep(0))
                return
            reply = self.out.pop()
            self.out.append(json.dumps({"t": msg["t"], "i": -1, "e": "unrelated"}))
            if self.reply_first:
                self.out.append(reply)
            self.out.extend(self.pushes)
            if not self.reply_first:
                self.out.append(reply)
            self.pushes.clear()

    def recv(self, timeout):
        if not self.out:
            raise TimeoutError
        raw = self.out.popleft()
        msg = json.loads(raw)
        if not self.identity and msg["t"].startswith("State:") and msg.get("o") == "full":
            for key in ("mode", "started_at", "ended_at", "exit_code", "run_id"):
                msg["v"].pop(key, None)
            if not self.modern:
                msg["v"].pop("runtime_device", None)
            return json.dumps(msg)
        return raw


class Tests(unittest.TestCase):
    def setUp(self):
        self.stack = stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("server.service.config_path"))
        self.w = Wire()
        stack.callback(self.w.close)
        stack.enter_context(patch.object(weekly, "local", return_value=contextlib.nullcontext(self.w)))
        home = Path.cwd() / ".cache" / "weekly-tests"
        stack.enter_context(patch.object(Path, "home", return_value=home))
        stack.enter_context(patch.multiple(weekly, POLL=0.002, SETTLE=0.002))
        self.err = err = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

        def evidence():
            for line in err.getvalue().splitlines():
                if not line.startswith("周检记录 "):
                    continue
                path = Path(line.removeprefix("周检记录 "))
                self.assertNotIn("DO-NOT-LOG", path.read_text(encoding="utf-8"))
        stack.callback(evidence)

    def audit(self, **changes):
        return weekly.weekly(**dict({"authorized": True, "device": DEVICE, "profile": TARGET, "timeout": 1},
                                    **changes))

    def blocked(self, **kwargs):
        with self.assertRaises(weekly.Unsafe), self.audit(**kwargs):
            self.fail("device access")
        self.assertEqual(self.w.calls, [])

    def normal(self):
        with self.audit() as check:
            self.assertEqual(check(), DEVICE)
            self.assertEqual({k: self.w.service.states[TARGET][k] for k in weekly.OFF}, weekly.OFF)
            self.assertFalse(self.w.service.workers[TARGET].is_alive())
        self.assertEqual(self.w.calls, ["stop", "start"])
        self.assertTrue(self.w.service.states[TARGET]["running"])

    def identity(self):
        self.w.modern = self.w.identity = True
        self.w.service.states[TARGET].update(runtime_device=DEVICE, run_id="first", mode="scheduler",
                                             started_at=time.time()-30, ended_at=None, exit_code=None)

    def test_identity_round_trip(self):
        self.identity()
        self.normal()
        self.assertNotEqual(self.w.service.states[TARGET]["run_id"], "first")

    def test_identity_already_stopped(self):
        self.identity()
        self.test_already_stopped()

    def test_identity_single(self):
        self.identity()
        self.w.service.states[TARGET]["mode"] = "single"
        self.test_single()

    def test_identity_user_restart(self):
        self.identity()
        self.test_user_start_then_stop()

    def test_identity_restore_wrong_ack(self):
        self.identity()
        handler = self.w.hub.rpc_handlers["State", "start"]
        def stale(*args):
            handler(*args)
            return "stale"
        self.w.hub.rpc_handlers["State", "start"] = stale
        with self.assertRaises(weekly.Unsafe), self.audit():
            pass
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_identity_stop_wrong_ack(self):
        self.identity()
        self.w.hub.rpc_handlers["State", "stop"] = lambda *_: "wrong"
        with self.assertRaises(weekly.Unsafe), self.audit():
            pass
        self.assertEqual(self.w.calls, ["stop"])

    def test_identity_previous_return_is_not_idle(self):
        self.identity()
        self.w.service.states[TARGET]["started_at"] = time.time()
        self.blocked(timeout=0.05)

    def test_identity_takeover(self):
        self.identity()
        def change(n):
            if n == 2:
                self.w.service.states[TARGET]["run_id"] = "other"
        self.w.hook = change
        self.blocked()

    def test_identity_incomplete(self):
        self.identity()
        del self.w.service.states[TARGET]["run_id"]
        self.blocked()

    def test_identity_mode_conflict(self):
        self.identity()
        self.w.service.states[TARGET]["mode"] = "single"
        self.blocked()

    def other_running(self, *, legacy=False):
        if legacy:
            # Older servers can still be running during a weekly check. Reproduce
            # their snapshot/add overlap and lack of row IDs in the wire fixture.
            hub = self.w.hub
            subscribe = hub.subscribe

            def legacy_log(config, level, message):
                entry = {"l": level, "m": message, "t": time.time()}
                with hub._log_lock:
                    hub.log_cache.setdefault(config, deque(maxlen=500)).append(entry)
                hub.push(f"Log:{config}", "add", entry)

            async def legacy_subscribe(ws, topic):
                if not topic.startswith("Log:"):
                    return await subscribe(ws, topic)
                with hub._log_lock:
                    rows = list(hub.log_cache.get(topic[4:], ()))
                hub._register(ws, topic)
                await ws.send_text(json.dumps({"t": topic, "o": "full", "v": rows}))

            hub.log, hub.subscribe = legacy_log, legacy_subscribe
        self.w.service.states["other"] = dict(ON, current="单次")
        self.w.hub.log("other", 1, "Device connected: 192.0.2.2:5555")
        self.w.hub.log("other", 1, "Run task: test")
        self.w.pushes.clear()
        self.w.real_queue()

    def overlap(self, refresh, count=1, *, rollover=False):
        self.other_running(legacy=True)
        other_state = self.w.service.states["other"].copy()
        other_cfg = self.w.other.copy()
        cache = self.w.hub.log_cache["other"]
        if rollover:
            cache.extendleft([{"m": "older", "l": 1, "t": 1}] * (500 - len(cache)))
        subscribe = self.w.hub.subscribe

        async def interleave(ws, topic):
            if topic == "Log:other" and self.w.refresh == refresh:
                for i in range(count):
                    self.w.hub.log("other", 1, f"queue {i}")
            await subscribe(ws, topic)
        self.w.hub.subscribe = interleave
        self.normal()
        logs = [m for m in self.w.frames if m["t"] == "Log:other"]
        index = next(i for i, frame in enumerate(logs) if frame["o"] == "add")
        self.assertEqual(logs[index - 1]["o"], "full")
        self.assertEqual(logs[index - 1]["v"][-count:], [m["v"] for m in logs[index:index + count]])
        self.assertEqual(self.w.controls, [("State:sample", "stop"), ("State:sample", "start")])
        self.assertEqual(self.w.service.states["other"], other_state)
        self.assertEqual(self.w.other, other_cfg)
        self.assertNotIn("other", self.w.service.workers)
        self.assertEqual(sum(e["m"].startswith("queue ") for e in cache), count)
        self.assertIn("已恢复调度", self.journal())

    def journal(self):
        line = next(x for x in self.err.getvalue().splitlines() if x.startswith("周检记录 "))
        return Path(line.removeprefix("周检记录 ")).read_text(encoding="utf-8")

    def split_queue(self, refresh, count, cut, *, one_per_reply=False, identical=False, hold_snapshots=0):
        """Pause the legacy producer between cache append and push without editing frames."""
        self.other_running(legacy=True)
        hub = self.w.hub
        cache = hub.log_cache["other"]
        if count > 2:
            cache.extendleft([{"m": "older", "t": 1, "l": 1}] * (500 - len(cache)))
        subscribe, push, send = hub.subscribe, hub.push, self.w.send_text
        waiting = deque()
        blocked = threading.Event()

        def hold(topic, op, value):
            if topic == "Log:other" and threading.current_thread() is not threading.main_thread():
                gate, _ = waiting[-1]
                blocked.set()
                if not gate.wait(5):
                    return
            push(topic, op, value)

        def release():
            gate, worker = waiting.popleft()
            gate.set()
            worker.join(2)
            self.assertFalse(worker.is_alive())

        def cleanup():
            while waiting:
                release()

        self.stack.callback(cleanup)

        async def interleave(ws, topic):
            if topic == "Log:other" and self.w.refresh == refresh:
                for index in range(count):
                    args = ("other", 1, "repeat" if identical else f"split {index}")
                    if index < cut:
                        hub.log(*args)
                        continue
                    blocked.clear()
                    worker = threading.Thread(target=hub.log, args=args)
                    waiting.append((threading.Event(), worker))
                    worker.start()
                    self.assertTrue(blocked.wait(2))
            await subscribe(ws, topic)

        async def after_reply(text):
            await send(text)
            if waiting and self.w.refresh >= refresh + hold_snapshots and "i" in json.loads(text):
                if one_per_reply:
                    release()
                else:
                    cleanup()

        hub.push, hub.subscribe, self.w.send_text = hold, interleave, after_reply

    def split_restore(self, refresh, count, cut):
        self.split_queue(refresh, count, cut)
        state = self.w.service.states["other"].copy()
        cfg = self.w.other.copy()
        self.normal()
        frames = self.w.frames
        adds = [i for i, m in enumerate(frames) if m["t"] == "Log:other" and m.get("o") == "add"]
        full = [i for i, m in enumerate(frames) if m["t"] == "Log:other" and m.get("o") == "full"]
        start, end = full[refresh - 1:refresh + 1]
        ack = next(i for i in range(start, end) if "i" in frames[i])
        self.assertEqual(len(adds), count)
        self.assertTrue(start < adds[0] <= adds[cut-1] < ack < adds[cut] <= adds[-1] < end)
        self.assertEqual(frames[start]["v"][-count:], [frames[i]["v"] for i in adds])
        self.assertEqual(frames[start]["v"], frames[end]["v"])
        self.assertEqual(self.w.controls, [("State:sample", "stop"), ("State:sample", "start")])
        self.assertIn("已恢复调度", self.journal())
        self.assertEqual(self.w.service.states["other"], state)
        self.assertEqual(self.w.other, cfg)
        self.assertNotIn("other", self.w.service.workers)

    def delayed_restore(self, refresh, count, hold, duplicate=False, cut=0, insert=False):
        self.split_queue(refresh, count, cut, hold_snapshots=hold, identical=duplicate)
        state = self.w.service.states["other"].copy()
        cfg = self.w.other.copy()
        hub = self.w.hub

        def hook(n):
            if duplicate and n == refresh + hold + 1:
                hub.log("other", 1, "repeat")
                self.w.run(asyncio.sleep(0))
            if insert and n == refresh + 1:
                hub.log("other", 1, "repeat" if duplicate else "overtake")
                hub.log("other", 2, "overtake")
                self.w.run(asyncio.sleep(0))
        self.w.hook = hook
        with patch.object(time, "time", return_value=time.time()), self.audit() as check:
            for _ in range(3 if count == 2 and not cut and hold == 1 else 7):
                self.assertEqual(check(), DEVICE)
        frames = self.w.frames
        full = [i for i, m in enumerate(frames) if m["t"] == "Log:other" and m.get("o") == "full"]
        adds = [i for i, m in enumerate(frames) if m["t"] == "Log:other" and m.get("o") == "add"]
        start, last = full[refresh - 1], full[refresh + hold - 1]
        self.assertEqual(sum(start < i < full[refresh] for i in adds), cut + 2 * insert)
        self.assertEqual(len(adds), count + int(duplicate) + 2 * insert)
        if not insert and not cut:
            self.assertTrue(last < adds[0])
            self.assertEqual(frames[start]["v"][-count:], [frames[i]["v"] for i in adds[:count]])
        self.assertEqual(frames[full[-1]]["v"], list(hub.log_cache["other"]))
        self.assertEqual(self.w.controls, [("State:sample", "stop"), ("State:sample", "start")])
        self.assertIn("已恢复调度", self.journal())
        self.assertTrue(self.w.service.states[TARGET]["running"])
        self.assertEqual(self.w.service.states["other"], state)
        self.assertEqual(self.w.other, cfg)
        self.assertNotIn("other", self.w.service.workers)

    def test_zero_overtaken_by_new_rows(self):
        self.delayed_restore(4, 4, 3, insert=True)

    def test_zero_overtaken_by_identical_rows(self):
        self.delayed_restore(6, 4, 3, duplicate=True, insert=True)

    def test_partial_overtaken_by_new_rows(self):
        self.delayed_restore(4, 4, 3, cut=1, insert=True)

    def test_partial_overtaken_by_identical_rows(self):
        self.delayed_restore(6, 4, 3, duplicate=True, cut=1, insert=True)

    def check_multiple_replies(self, identical):
        self.split_queue(2, 9, 1, one_per_reply=True, identical=identical)
        session = weekly.Session(self.w)
        session.refresh()
        cache = self.w.hub.log_cache["other"]
        with patch.object(time, "time", return_value=time.time()):
            session.refresh()
            for _ in range(8):
                session.rpc("Meta", "webui_get")
                self.assertEqual(session.data["Log:other"], list(cache))
            messages = self.w.frames
            adds = [i for i, m in enumerate(messages) if m.get("o") == "add" and m["t"] == "Log:other"]
            self.assertEqual(len(adds), 9)
            for a, b in zip(adds, adds[1:]):
                self.assertTrue(any("i" in m for m in messages[a+1:b]))
            # A genuine extra occurrence can have exactly the same three fields.
            self.w.hub.log("other", 1, cache[-1]["m"])
            self.w.run(asyncio.sleep(0))
            session.rpc("Meta", "webui_get")
            self.assertEqual(session.data["Log:other"], list(cache))
            self.assertEqual(session.refresh()["other"]["Log"], list(cache))

    def test_split_many_replies(self):
        self.check_multiple_replies(False)

    def test_split_identical_repeats(self):
        self.check_multiple_replies(True)

    def test_split_across_snapshots(self):
        self.split_queue(2, 9, 1, one_per_reply=True)
        session = weekly.Session(self.w)
        session.refresh()
        for _ in range(10):
            self.assertEqual(session.refresh()["other"]["Log"], list(self.w.hub.log_cache["other"]))

    def test_split_late_delta_after_unchanged_snapshots(self):
        self.split_queue(2, 2, 1, hold_snapshots=3)
        session = weekly.Session(self.w)
        session.refresh()
        for _ in range(6):
            self.assertEqual(session.refresh()["other"]["Log"], list(self.w.hub.log_cache["other"]))

    def test_zero_cross_topic(self):
        self.split_queue(2, 4, 0, hold_snapshots=3)
        session = weekly.Session(self.w)
        hub = self.w.hub
        with patch.object(time, "time", return_value=time.time()):
            session.refresh()
            session.refresh()
            for name in (TARGET, "other", TARGET):
                hub.log(name, 1, "split 0")
                self.w.run(asyncio.sleep(0))
                session.rpc("Meta", "webui_get")
            for _ in range(6):
                rows = session.refresh()
                for name in (TARGET, "other"):
                    self.assertEqual(rows[name]["Log"], list(hub.log_cache[name]))
                    self.assertEqual(sum(e["m"] == "split 0" for e in rows[name]["Log"]), 2)
            for name in (TARGET, "other"):
                self.assertFalse(any(e and e["m"] == "split 0" for e in session.logs[f"Log:{name}"].owed))

    def test_zero_pending_does_not_bridge_gap(self):
        self.split_queue(2, 4, 0, hold_snapshots=3)
        session = weekly.Session(self.w)
        for _ in range(5):
            session.refresh()
        cache = self.w.hub.log_cache["other"]
        cache.extend({"l": 1, "t": i, "m": "unrelated"} for i in range(500))
        with self.assertRaisesRegex(weekly.Unsafe, "断档"):
            session.refresh()

    def test_zero_missing_push_in_snapshot(self):
        self.split_queue(2, 2, 0, hold_snapshots=3)
        session = weekly.Session(self.w)
        for _ in range(3):
            session.refresh()
        self.w.hub.push("Log:other", "add", {"l": 2, "t": 1, "m": "split 0"})
        self.w.run(asyncio.sleep(0))
        with self.assertRaisesRegex(weekly.Unsafe, "断档"):
            session.refresh()

    def test_split_does_not_defer_restart(self):
        self.split_queue(2, 4, 1, one_per_reply=True)
        session = weekly.Session(self.w)
        session.refresh()
        session.refresh()
        self.w.hub.log("other", 1, weekly.INIT)
        self.w.run(asyncio.sleep(0))
        with self.assertRaisesRegex(weekly.Unsafe, "初始化"):
            session.rpc("Meta", "webui_get")

    def test_split_does_not_defer_device_conflict(self):
        self.split_queue(2, 4, 1, one_per_reply=True)
        session = weekly.Session(self.w)
        session.refresh()
        session.refresh()
        self.w.hub.log("other", 1, f"Device connected: {DEVICE}")
        self.w.run(asyncio.sleep(0))
        with self.assertRaisesRegex(weekly.Unsafe, "设备"):
            session.rpc("Meta", "webui_get")

    def test_split_still_rejects_gap(self):
        self.split_queue(2, 4, 1, one_per_reply=True)
        session = weekly.Session(self.w)
        session.refresh()
        session.refresh()
        self.w.hub.log_cache["other"] = deque([{"t": 1, "l": 1, "m": "unrelated"}], maxlen=500)
        with self.assertRaisesRegex(weekly.Unsafe, "断档"):
            session.refresh()

    def test_split_does_not_hide_takeover(self):
        self.split_queue(4, 9, 1, one_per_reply=True)

        def hook(n):
            if n == 5:
                self.w.hub.push("EventConfig:sample", "full", [dict(self.w.events[0], enabled=False)])
                self.w.hub.push("EventConfig:sample", "full", self.w.events)
        self.w.hook = hook
        with self.assertRaisesRegex(weekly.Unsafe, "接管"), self.audit():
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])
        self.assertIn("接管告警", self.journal())

    def test_split_snapshot_corrects_actual_duplicate(self):
        self.other_running(legacy=True)
        session = weekly.Session(self.w)
        hub = self.w.hub
        cache = hub.log_cache["other"]
        session.refresh()
        with patch.object(time, "time", return_value=time.time()):
            cache.extend([{"t": time.time(), "m": m, "l": 1} for m in ("A", "B")])
            session.refresh()
            hub.log("other", 1, "A")
            self.w.run(asyncio.sleep(0))
            session.rpc("Meta", "webui_get")
            self.assertEqual(session.refresh()["other"]["Log"], list(cache))
            self.assertEqual([r["m"] for r in cache][-3:], ["A", "B", "A"])

    def test_overlap_during_stop(self):
        self.overlap(4)

    def test_overlap_during_device_check(self):
        self.overlap(6)

    def test_overlap_batch_rollover(self):
        self.overlap(4, count=4, rollover=True)

    def test_overlap_identical_rows_and_new_repeats(self):
        self.other_running(legacy=True)
        session = weekly.Session(self.w)
        session.refresh()
        hub = self.w.hub
        subscribe = hub.subscribe
        fixed = time.time()

        async def interleave(ws, topic):
            if topic == "Log:other" and self.w.refresh == 2:
                with patch.object(time, "time", return_value=fixed):
                    hub.log("other", 1, "repeat")
                    hub.log("other", 1, "repeat")
                    await subscribe(ws, topic)
                    hub.log("other", 1, "repeat")
                    hub.log("other", 2, "repeat")
                with patch.object(time, "time", return_value=fixed + 1):
                    hub.log("other", 2, "repeat")
            else:
                await subscribe(ws, topic)
        hub.subscribe = interleave
        for _ in range(2):
            rows = session.refresh()["other"]["Log"]
            self.assertEqual(rows, list(hub.log_cache["other"]))
            self.assertEqual([e["l"] for e in rows if e["m"] == "repeat"], [1, 1, 1, 2, 2])

    def test_overlap_topic_isolation(self):
        self.other_running()
        session = weekly.Session(self.w)
        session.refresh()
        hub = self.w.hub
        subscribe = hub.subscribe

        async def interleave(ws, topic):
            if topic == "Log:other" and self.w.refresh == 2:
                with patch.object(time, "time", return_value=time.time()):
                    hub.log("other", 1, "parallel")
                    hub.log(TARGET, 1, "parallel")
            await subscribe(ws, topic)
        hub.subscribe = interleave
        result = session.refresh()
        for name in (TARGET, "other"):
            self.assertEqual(result[name]["Log"], list(hub.log_cache[name]))
            self.assertEqual(result[name]["Log"][-1]["m"], "parallel")

    def test_overlap_unchanged_snapshot_does_not_consume_repeat(self):
        self.other_running(legacy=True)
        session = weekly.Session(self.w)
        hub = self.w.hub
        session.refresh()
        session.refresh()
        prior = hub.log_cache["other"][-1]
        with patch.object(time, "time", return_value=prior["t"]):
            hub.log("other", prior["l"], prior["m"])
        self.w.run(asyncio.sleep(0))
        session.rpc("Meta", "webui_get")
        self.assertEqual(session.data["Log:other"], list(hub.log_cache["other"]))
        self.assertEqual(session.refresh()["other"]["Log"][-2:], [prior, prior])

    def test_overlap_nonprefix_preserved(self):
        self.other_running(legacy=True)
        session = weekly.Session(self.w)
        hub = self.w.hub
        subscribe = hub.subscribe

        async def interleave(ws, topic):
            await subscribe(ws, topic)
            if topic == "Log:other":
                item = hub.log_cache["other"][-1]
                hub.log("other", 1, "new entry")
                with patch.object(time, "time", return_value=item["t"]):
                    hub.log("other", item["l"], item["m"])
        hub.subscribe = interleave
        self.assertEqual(session.refresh()["other"]["Log"], list(hub.log_cache["other"]))

    def test_overlap_cannot_hide_restart(self):
        self.other_running()
        subscribe = self.w.hub.subscribe

        async def interleave(ws, topic):
            if topic == "Log:other" and self.w.refresh == 3:
                self.w.hub.log("other", 1, weekly.INIT)
            await subscribe(ws, topic)
        self.w.hub.subscribe = interleave
        self.blocked()

    def test_overlap_cannot_bridge_gap(self):
        self.other_running()
        subscribe = self.w.hub.subscribe

        async def interleave(ws, topic):
            if topic == "Log:other" and self.w.refresh == 3:
                cache = self.w.hub.log_cache["other"]
                cache.popleft()
                self.w.hub.log("other", 1, "lost beginning")
            await subscribe(ws, topic)
        self.w.hub.subscribe = interleave
        self.blocked()

    def test_current_log_snapshot_boundary(self):
        self.other_running(legacy=False)
        hub = self.w.hub
        subscribe = hub.subscribe

        async def interleave(ws, topic):
            if topic == "Log:other" and self.w.refresh == 2:
                with patch.object(time, "time", return_value=time.time()):
                    hub.log("other", 1, "repeat")
                    hub.log("other", 1, "repeat")
            await subscribe(ws, topic)

        hub.subscribe = interleave
        self.normal()
        logs = [m for m in self.w.frames if m["t"] == "Log:other"]
        self.assertFalse(any(m["o"] == "add" for m in logs))
        rows = [r for r in logs[-1]["v"] if r["m"] == "repeat"]
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])
        self.assertEqual(self.w.controls, [("State:sample", "stop"), ("State:sample", "start")])

    def test_real_queue_normal(self):
        self.w.real_queue()
        self.normal()

    def test_close_in_progress(self):
        self.w.real_queue()
        self.w.closing = True

        def hook(n):
            if n == 5:
                self.assertEqual(self.w.calls, ["stop"])
                self.assertTrue(self.w.service.workers[TARGET].is_alive())
                self.w.finish()
        self.w.hook = hook
        self.normal()

    def test_close_never_returns(self):
        self.w.real_queue()
        self.w.closing = True
        with patch.object(weekly, "CONTROL_TIMEOUT", 0), self.assertRaises(weekly.Unsafe), self.audit():
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])

    def modern(self, serial=DEVICE):
        self.w.modern = True
        self.w.service.states[TARGET]["runtime_device"] = serial

    def truncate(self):
        log = self.w.hub.log_cache[TARGET]
        for _ in range(3):
            log.popleft()
        log.extendleft([{"m": "old", "t": 1, "l": 1}] * (500 - len(log)))

    def test_runtime_device_first_read_after_rollover(self):
        self.modern()
        self.truncate()
        self.w.real_queue()
        row = weekly.Session(self.w).refresh()[TARGET]
        self.assertEqual(row["serial"], DEVICE)
        self.assertTrue(row["idle_evidence"])
        self.assertEqual(self.w.calls, [])

    def test_new_subscription_after_success_without_connection_history(self):
        self.w.finish()
        self.w.modern = True
        self.w.service.start(TARGET)
        self.assertTrue(self.w.service.threads[TARGET].ready.wait(1))
        self.assertTrue(any(frame["t"] == "State:sample" and frame["v"].get("runtime_device") == DEVICE
                            for frame in map(json.loads, self.w.pushes)))
        for i in range(500):
            self.w.hub.log(TARGET, 1, f"action {i}")
        row = weekly.Session(self.w).refresh()[TARGET]
        self.assertEqual(row["serial"], DEVICE)
        self.assertFalse(row["idle_evidence"])
        self.assertEqual(row["mode"], "未知")

    def rename(self, directory, name):
        cfg = self.w.cfg if directory == TARGET else self.w.other
        with patch("core.config.config_set.ConfigSet") as config:
            def save(values, *, expected):
                self.assertEqual(expected, cfg.get("_revision", "initial"))
                cfg.update(values, _revision=name)
                return name
            config.return_value.set_fields.side_effect = save
            result = self.w.service.config_rename(directory, name, cfg.get("_revision", "initial"))
            self.assertEqual(result["type"], "ack")
            config.assert_called_once_with(directory)
        self.w.run(asyncio.sleep(0))

    def other_rename(self, modern, revert):
        if modern:
            self.modern()
        self.other_running()
        if modern:
            self.w.service.states["other"]["runtime_device"] = "192.0.2.2:5555"
        with self.audit() as check:
            start = len(self.w.frames)
            names = ["新名称", "同名"] if revert else ["新名称"]
            for name in names:
                self.rename("other", name)
            frames = self.w.frames[start:]
            self.assertEqual([f["v"][1]["name"] for f in frames if f["t"] == "ConfigScan"], names)
            self.assertEqual([f["v"]["name"] for f in frames if f["t"] == "ConfigArg:other"], names)
            self.assertEqual(check(), DEVICE)
        self.assertEqual(self.w.controls, [("State:sample", "stop"), ("State:sample", "start")])
        self.assertIn("已恢复调度", self.journal())
        self.assertNotIn("接管告警", self.journal())
        self.assertTrue(self.w.service.get_state(TARGET)["running"])

    def test_other_rename_modern(self):
        self.other_rename(True, False)

    def test_other_rename_reverted_modern(self):
        self.other_rename(True, True)

    def test_other_rename_legacy(self):
        self.other_rename(False, False)

    def test_other_rename_reverted_legacy(self):
        self.other_rename(False, True)

    def test_target_rename_reverted_is_takeover(self):
        self.modern()
        self.w.real_queue()
        with self.assertRaises(weekly.Unsafe), self.audit() as check:
            self.rename(TARGET, "新名称")
            self.rename(TARGET, "同名")
            check()
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])
        self.assertIn("接管告警", self.journal())

    def scan_reverted(self, change):
        self.modern()
        self.w.real_queue()
        with self.assertRaises(weekly.Unsafe), self.audit() as check:
            original = self.w.service.provide_config_scan()
            for value in (change(*original), original):
                self.w.hub.push("ConfigScan", "full", value)
            self.w.run(asyncio.sleep(0))
            check()
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])

    def test_scan_reordered_directories(self):
        self.modern()
        self.w.real_queue()
        with self.audit() as check:
            snapshot = self.w.service.provide_config_scan()
            self.w.hub.push("ConfigScan", "full", snapshot[::-1])
            self.assertEqual(check(), DEVICE)
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_scan_initial_target_name_mismatch(self):
        self.modern()
        original = self.w.hub.providers["ConfigArg"]
        self.w.hub.register_provider("ConfigArg", lambda d: dict(original(d), name="改名")
                                     if d == TARGET else original(d))
        self.blocked()

    def test_scan_target_rename(self):
        self.scan_reverted(lambda a, b: [dict(a, name="目标改名"), b])

    def test_scan_added_directory(self):
        self.scan_reverted(lambda a, b: [a, b, dict(b, dir="new")])

    def test_scan_removed_directory(self):
        self.scan_reverted(lambda a, b: [a])

    def test_scan_replaced_directory(self):
        self.scan_reverted(lambda a, b: [a, dict(b, dir="replacement")])

    def test_scan_duplicate_directory(self):
        self.scan_reverted(lambda a, b: [a, b, dict(b, dir="OTHER")])

    def test_scan_transient_error(self):
        self.scan_reverted(lambda a, b: [a, dict(b, error="invalid")])

    def test_scan_unrelated_name_with_extra_change(self):
        self.scan_reverted(lambda a, b: [a, dict(b, name="新名称", extra=True)])

    def test_scan_other_setting(self):
        self.modern()
        self.other_running()
        self.w.service.states["other"]["runtime_device"] = "192.0.2.2:5555"
        with self.audit() as check:
            self.w.other["autostart"] = True
            self.w.hub.push_full("ConfigArg:other")
            self.assertEqual(check(), DEVICE)
        self.assertEqual(self.w.calls, ["stop", "start"])

    def other_binding_frames(self, stage, modern=True, unrelated=False):
        if modern:
            self.modern()
        self.other_running()
        if modern:
            self.w.service.states["other"]["runtime_device"] = "192.0.2.2:5555"

        def inject():
            changed = dict(self.w.other, name="显示名") if unrelated else dict(self.w.other, adbIP="192.0.2.1")
            for cfg in (changed, self.w.other):
                self.w.hub.push("ConfigArg:other", "full", cfg)
            self.w.run(asyncio.sleep(0))

        if stage == "first":
            # First binding is already inconsistent. Actual state arrives later.
            subscribe = self.w.hub.subscribe

            async def first(ws, topic):
                if topic == "ConfigArg:other" and self.w.refresh == 1:
                    self.w.other["adbIP"] = "192.0.2.1"
                    await subscribe(ws, topic)
                    self.w.other["adbIP"] = "192.0.2.2"
                    self.w.hub.push(topic, "full", self.w.other)
                else:
                    await subscribe(ws, topic)
            self.w.hub.subscribe = first
        elif stage == "second":
            self.w.hook = lambda n: inject() if n == 2 else None
        if unrelated:
            self.normal()
            return
        allowed = False
        try:
            with self.audit() as check:
                if stage in ("step", "restore"):
                    inject()
                if stage != "restore":
                    check()
                    allowed = True
        except weekly.Unsafe:
            pass
        ips = [f["v"]["adbIP"] for f in self.w.frames if f["t"] == "ConfigArg:other"]
        self.assertIn(["192.0.2.1", "192.0.2.2"], [ips[i:i + 2] for i in range(len(ips))])
        expected = [] if stage in ("first", "second") else ["stop"]
        self.assertEqual(self.w.calls, expected, (ips, allowed, self.w.calls))
        self.assertFalse(allowed)
        self.assertIn("绑定与实际设备不一致", self.journal())
        self.assertNotIn("其他配置占用目标", self.journal())
        if expected:
            self.assertIn("尚未恢复", self.journal())
            self.assertIn("尚未恢复", self.err.getvalue())
            self.assertFalse(self.w.service.get_state(TARGET)["running"])

    def test_other_binding_read_only_first_push_during_subscription(self):
        self.modern()
        self.other_running()
        self.w.service.states["other"]["runtime_device"] = "192.0.2.2:5555"
        get_config = self.w.service.provide_config_arg
        drained = threading.Event()

        def paused(directory):
            cfg = get_config(directory)
            if directory == "other":
                for value in (dict(cfg, adbIP="192.0.2.1"), cfg):
                    self.w.hub.push("ConfigArg:other", "full", value)
                self.w.loop.call_soon_threadsafe(self.w.loop.call_soon, drained.set)
                self.assertTrue(drained.wait(2))
            return cfg

        self.w.hub.register_provider("ConfigArg", paused)
        with self.assertRaisesRegex(weekly.Unsafe, "绑定"):
            weekly.Session(self.w).refresh()
        self.assertEqual([f["v"]["adbIP"] for f in self.w.frames if f["t"] == "ConfigArg:other"],
                         ["192.0.2.1", "192.0.2.2"])
        self.assertEqual(self.w.calls, [])

    def test_other_binding_first_snapshot(self):
        self.other_binding_frames("first")

    def test_other_binding_second_read(self):
        self.other_binding_frames("second")

    def test_other_binding_before_step(self):
        self.other_binding_frames("step")

    def test_other_binding_before_restore(self):
        self.other_binding_frames("restore")

    def test_other_binding_legacy_before_step(self):
        self.other_binding_frames("step", modern=False)

    def test_other_unrelated_update_is_safe(self):
        self.other_binding_frames("second", unrelated=True)

    def test_runtime_device_binding_reverted_while_checking(self):
        self.modern()
        self.w.real_queue()
        with self.assertRaises(weekly.Unsafe), self.audit() as check:
            self.w.hub.push("ConfigArg:sample", "full", dict(self.w.cfg, adbPort="5556"))
            self.w.hub.push("ConfigArg:sample", "full", self.w.cfg)
            self.w.run(asyncio.sleep(0))
            check()
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])

    def test_runtime_device_malformed_push_prevents_restore(self):
        self.modern()
        with self.assertRaises(weekly.Unsafe), self.audit() as check:
            self.w.out.append(json.dumps({"t": "State:sample", "o": "full",
                                          "v": dict(weekly.OFF, runtime_device=DEVICE)}))
            check()
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])

    def test_runtime_device_stop_and_restore_after_rollover(self):
        self.modern()
        self.truncate()
        self.w.real_queue()
        self.normal()
        self.assertEqual(self.w.service.get_state(TARGET)["runtime_device"], DEVICE)

    def invalid_runtime_device(self, value):
        self.modern(value)
        self.blocked()

    def test_runtime_device_null_on_read_only(self):
        self.modern(None)
        row = weekly.Session(self.w).refresh()[TARGET]
        self.assertIsNone(row["serial"])
        self.assertFalse(row["idle_evidence"])

    def test_runtime_device_other_conflict_during_check(self):
        self.modern()
        with self.assertRaises(weekly.Unsafe), self.audit() as check:
            self.w.service.states["other"] = dict(ON, runtime_device=DEVICE)
            check()
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])

    def test_runtime_device_empty_during_check_does_not_restore(self):
        self.modern()
        with self.assertRaises(weekly.Unsafe), self.audit() as check:
            self.w.service.states["other"] = dict(ON, runtime_device=None)
            self.w.hub.log("other", 1, "Device connected: 192.0.2.2:5555")
            self.w.hub.log("other", 1, weekly.START)
            check()
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])

    def test_runtime_device_other_after_rollover(self):
        self.modern()
        self.other_running()
        self.w.service.states["other"]["runtime_device"] = "192.0.2.2:5555"
        self.w.hub.log_cache["other"].popleft()
        self.normal()

    def test_runtime_device_wrong_after_restart(self):
        self.modern()
        self.w.restore_device = "192.0.2.2:5555"
        with self.assertRaises(weekly.Unsafe), self.audit() as check:
            self.assertEqual(check(), DEVICE)
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_runtime_device_excludes_old_run_conflicts(self):
        self.modern()
        log = self.w.hub.log_cache[TARGET]
        log.extendleft([dict(log[0], m=f"Device connected: 192.0.2.{i}:5555") for i in (2, 3)])
        self.normal()

    def test_runtime_device_current_conflict(self):
        self.modern()
        self.w.hub.log_cache[TARGET][1]["m"] = "Device connected: 192.0.2.2:5555"
        self.blocked()

    def test_runtime_device_binding_changed_without_logs(self):
        self.modern()
        self.truncate()
        self.w.cfg["adbIP"] = "192.0.2.2"
        self.blocked(device="192.0.2.2:5555")

    def test_runtime_device_target_changed(self):
        self.modern()
        self.truncate()
        self.blocked(device="192.0.2.2:5555")

    def test_runtime_device_other_occupies_target(self):
        self.modern()
        self.other_running()
        self.w.service.states["other"]["runtime_device"] = DEVICE
        self.blocked()

    def test_runtime_device_transient_change(self):
        self.modern()

        def hook(n):
            if n == 2:
                for value in (None, DEVICE):
                    self.w.out.append(json.dumps({"t": "State:sample", "o": "full",
                                                  "v": dict(ON, runtime_device=value)}))
        self.w.hook = hook
        self.blocked()

    def test_runtime_device_downgrade(self):
        self.modern()
        self.w.hook = lambda n: setattr(self.w, "modern", n == 1)
        self.blocked()

    def test_runtime_device_empty_after_restart(self):
        self.modern()
        self.w.restore_device = None
        with self.assertRaises(weekly.Unsafe), self.audit() as check:
            self.assertEqual(check(), DEVICE)
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_runtime_device_stale_while_stopped(self):
        self.modern()
        self.w.finish()
        self.modern()
        self.blocked()

    def test_runtime_device_log_gap_without_connect_line(self):
        self.modern()
        self.truncate()

        def hook(n):
            if n == 2:
                self.w.hub.log_cache[TARGET][0] = {"m": "replacement", "t": 2}
        self.w.hook = hook
        self.blocked()

    def test_truncated_on_first_read(self):
        self.w.real_queue()
        log = self.w.hub.log_cache[TARGET]
        del log[1]
        del log[0]
        log.extendleft([{"m": "old", "t": 1}] * (500 - len(log)))
        self.blocked()

    def test_old_run_serial(self):
        self.w.real_queue()
        log = self.w.hub.log_cache[TARGET]
        log[0], log[1] = log[1], log[0]
        self.blocked()

    def test_wrong_runtime_address(self):
        self.w.real_queue()
        self.w.hub.log_cache[TARGET][1]["m"] = "Device connected: 192.0.2.2:5555"
        self.blocked()

    def test_online_confirmation(self):
        self.w.real_queue()
        self.w.hub.log_cache[TARGET][1]["m"] = f"Device [ {DEVICE} ] is online."
        self.normal()

    def test_continuous_rollover(self):
        self.w.real_queue()
        tail = list(self.w.hub.log_cache[TARGET])[3:]
        log = self.w.hub.log_cache[TARGET]
        self.w.service.states[TARGET] = dict(ON, current="日常")
        for _ in tail:
            log.pop()

        def hook(n):
            if n == 3:
                for i in range(505):
                    line = {"m": "Click", "l": 1, "t": time.time() - 17 + i / 1000}
                    log.append(line)
                    self.w.hub.push("Log:sample", "add", line)
                log.extend(tail)
                self.w.service._on_update(TARGET, ["暂无任务"])
                self.w.run(asyncio.sleep(0))
        self.w.hook = hook
        self.normal()

    def test_due_after_stop(self):
        self.w.real_queue()
        now = time.time()
        self.w.events[0]["next_tick"] = now + 12
        clock = patch.object(time, "time", side_effect=lambda: now + (15 if self.w.calls else 0))
        with clock, self.assertRaisesRegex(weekly.Unsafe, "停稳时任务"), self.audit():
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_due_before_later_step(self):
        self.w.real_queue()
        now = time.time()
        self.w.events[0]["next_tick"] = now + 12
        with (patch.object(time, "time", return_value=now) as clock,
              self.assertRaisesRegex(weekly.Unsafe, "保护期"), self.audit() as check):
            self.assertEqual(check(), DEVICE)
            clock.return_value += 2
            check()
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_due_before_admission(self):
        now = time.time()
        self.w.events[0]["next_tick"] = now + 12
        clock = patch.object(time, "time", side_effect=lambda: now + (15 if self.w.refresh >= 5 else 0))
        with clock, self.assertRaisesRegex(weekly.Unsafe, "保护期"), self.audit():
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_due_already_off(self):
        self.w.finish()
        self.w.events[0]["next_tick"] = 0
        with self.audit() as check:
            self.assertEqual(check(), DEVICE)
        self.assertEqual(self.w.calls, [])

    def stop_pushes(self, topic, *values):
        self.w.real_queue()
        original = self.w.service.stop

        def stop(config):
            original(config)
            for value in values:
                self.w.hub.push(topic, "full", value)
        self.w.service.stop = stop

    def test_plan_reverted_before_ack(self):
        self.stop_pushes("EventConfig:sample", [dict(self.w.events[0], enabled=False)], self.w.events)
        with self.assertRaises(weekly.Unsafe), self.audit():
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])
        flags = [m["v"][0]["enabled"] for m in self.w.frames if m["t"] == "EventConfig:sample"]
        self.assertIn([True, False, True], [flags[i:i+3] for i in range(len(flags)-2)])
        self.assertIn("接管", self.err.getvalue())

    def test_plan_reverted_while_stopped(self):
        self.w.real_queue()
        with self.assertRaises(weekly.Unsafe), self.audit() as check:
            self.w.hub.push("EventConfig:sample", "full", [dict(self.w.events[0], enabled=False)])
            self.w.hub.push("EventConfig:sample", "full", self.w.events)
            self.w.run(asyncio.sleep(0))
            check()
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])
        self.assertIn("接管", self.err.getvalue())

    def test_lost_history(self):
        self.w.real_queue()

        def hook(n):
            if n == 3:
                self.w.hub.log_cache[TARGET] = deque(
                    [{"m": "discontinuous", "t": 1}] * 499 + [{"m": weekly.RETURN, "t": 2}], maxlen=500)
        self.w.hook = hook
        self.blocked()

    def test_new_init_invalidates_device(self):
        self.w.real_queue()

        def hook(n):
            if n == 3:
                self.w.hub.log(TARGET, 1, weekly.INIT)
                self.w.hub.log(TARGET, 1, f"Device connected: {DEVICE}")
        self.w.hook = hook
        self.blocked()

    def test_identical_pushes(self):
        self.stop_pushes("EventConfig:sample", self.w.events, self.w.events)
        self.normal()

    def test_config_reverted_before_ack(self):
        self.stop_pushes("ConfigArg:sample", dict(self.w.cfg, autostart=True), self.w.cfg)
        with self.assertRaises(weekly.Unsafe), self.audit():
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])

    def test_push_before_reply(self):
        self.normal()

    def test_full_log_buffer(self):
        log = self.w.hub.log_cache[TARGET]
        log.extendleft([{"m": "old", "t": 1}] * (500 - len(log)))
        self.normal()

    def simulate_running(self):
        self.w.service.states[TARGET] = dict(ON, current="日常", waiting=["另一项"])
        log = self.w.hub.log_cache[TARGET]
        tail = list(log)[-3:]
        for _ in tail:
            log.pop()

        def finish():
            log.extend(tail)
            self.w.service.states[TARGET] = ON.copy()
        return finish

    def test_resources_updated_while_running(self):
        finish = self.simulate_running()

        def hook(n):
            if n == 3:
                self.w.cfg["pyroxene"]["time"] = time.time()
                finish()
        self.w.hook = hook
        self.normal()

    def test_reply_before_push(self):
        self.w.reply_first = True
        self.normal()

    def test_natural_finish_then_idle(self):
        finish = self.simulate_running()

        def hook(n):
            if n == 4:
                self.assertEqual(self.w.calls, [])
                finish()
        self.w.hook = hook
        self.normal()

    def test_already_stopped(self):
        self.w.finish()
        with self.audit() as check:
            check()
        self.assertEqual(self.w.calls, [])

    def test_single(self):
        self.w.hub.log(TARGET, 1, "Run task: test")
        self.w.hook = lambda n: self.w.finish() if n == 4 else None
        with self.audit() as check:
            check()
        self.assertEqual(self.w.calls, [])

    def test_exception(self):
        with self.assertRaisesRegex(ValueError, "黑屏"), self.audit():
            raise ValueError("黑屏")
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_early_return(self):
        def login():
            with self.audit():
                return
        login()
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_no_permission(self):
        self.blocked(authorized=False)

    def test_wrong_device(self):
        self.blocked(device="192.0.2.2:5555")

    def test_display_name(self):
        self.blocked(profile="同名")

    def test_unknown_binding(self):
        self.w.other["adbIP"] = "auto"
        self.w.service.states["other"] = ON.copy()
        self.blocked()

    def test_running_device_mismatch(self):
        self.w.hub.log_cache[TARGET].insert(1, {"m": "Device connected: 192.0.2.2:5555"})
        self.blocked()

    def test_config_change(self):
        with self.assertRaises(weekly.Unsafe), self.audit():
            self.w.cfg["name"] = "已更改"
        self.assertEqual(self.w.calls, ["stop"])

    def test_service_disconnect_during_check(self):
        with self.assertRaises(ConnectionError), self.audit():
            self.w.send = unittest.mock.Mock(side_effect=ConnectionError)
        self.assertEqual(self.w.calls, ["stop"])

    def test_lost_start_response(self):
        self.w.fault = "disconnect-start"
        with self.assertRaises(ConnectionError), self.audit():
            pass
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_stop_not_confirmed(self):
        self.w.hub.rpc_handlers["State", "stop"] = lambda *_: None
        with patch.object(weekly, "CONTROL_TIMEOUT", 0), self.assertRaises(weekly.Unsafe), self.audit():
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])

    def test_user_took_over_before_stop(self):
        self.w.hook = lambda n: self.w.finish() if n == 3 else None
        self.blocked()

    def test_no_waiting_queue(self):
        self.w.service.states[TARGET]["waiting"] = ["日常"]
        self.blocked(timeout=0.04)

    def test_new_occupant_after_stop(self):
        with self.assertRaises(weekly.Unsafe), self.audit() as check:
            self.w.service.states["other"] = ON.copy()
            self.w.other["adbIP"] = self.w.cfg["adbIP"]
            check()
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])

    def test_no_scheduler_evidence(self):
        self.w.hub.log_cache[TARGET].clear()
        self.blocked(timeout=0.04)

    def test_unfinished_return(self):
        self.w.cfg["pyroxene"]["time"] = 0
        self.blocked(timeout=0.04)

    def test_due_soon(self):
        self.w.events[0]["next_tick"] = time.time() + 3
        self.blocked(timeout=0.04)

    def test_second_check_catches_change(self):
        def hook(n):
            if n == 3:
                self.w.service.states[TARGET]["current"] = "新任务"
        self.w.hook = hook
        self.blocked(timeout=0.05)

    def test_other_runtime_unconfirmed(self):
        self.w.service.states["other"] = ON.copy()
        self.blocked()

    def test_other_proven_device(self):
        self.w.service.states["other"] = dict(ON, current="单次")
        self.w.hub.log("other", 1, "Device connected: 192.0.2.2:5555")
        self.w.hub.log("other", 1, "Run task: test")
        self.w.pushes.clear()
        self.normal()

    def test_profile_changed_after_stop(self):
        with self.assertRaises(weekly.Unsafe), self.audit():
            self.w.events[0]["next_tick"] += 100
        self.assertEqual(self.w.calls, ["stop"])

    def test_conflict(self):
        self.w.service.states["other"] = ON.copy()
        self.w.other["adbIP"] = self.w.cfg["adbIP"]
        self.blocked()

    def test_rebind(self):
        with self.assertRaises(weekly.Unsafe), self.audit():
            self.w.cfg["adbPort"] = "5556"
        self.assertEqual(self.w.calls, ["stop"])

    def test_takeover(self):
        with self.assertRaises(weekly.Unsafe), self.audit():
            self.w.service.start(TARGET)
        self.assertEqual(self.w.calls, ["stop"])

    def test_user_start_then_stop(self):
        with self.assertRaises(weekly.Unsafe), self.audit():
            self.w.service.start(TARGET)
            self.w.service.threads[TARGET].ready.wait(1)
            self.w.finish()
        self.assertEqual(self.w.calls, ["stop"])

    def test_disconnected(self):
        self.w.fault = "disconnect-stop"
        with self.assertRaises(ConnectionError), self.audit():
            self.fail("device access")
        self.assertEqual(self.w.calls, ["stop"])

    def test_noop_restore(self):
        self.w.hub.rpc_handlers["State", "start"] = lambda *_: None
        with self.assertRaises(weekly.Unsafe), self.audit():
            pass
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_rejected_restore(self):
        self.w.fault = "reject-start"
        with self.assertRaises(weekly.Unsafe), self.audit():
            pass
        self.assertEqual(self.w.calls, ["stop", "start"])

    def test_interrupted(self):
        with self.assertRaises(KeyboardInterrupt), self.audit():
            raise KeyboardInterrupt
        self.assertEqual(self.w.calls, ["stop", "start"])


class ReferenceTests(unittest.TestCase):
    def test_bounded_delivery_orders(self):
        # Independent append-only oracle. Only the oracle knows occurrence IDs;
        # the client receives complete wire entries with intentional collisions.
        checked = 0
        for length in range(1, 5):
            for letters in product("AB", repeat=length):
                for full, cut, delay, extra, order in product(
                        (False, True), range(length + 1), (0, 1, 3), ("A", "C"), ("before", "after")):
                    self.check_order(letters, full, cut, delay, extra, order)
                    checked += 1
        self.assertEqual(checked, 3072)

    def check_order(self, letters, full, cut, delay, extra, order):
        length = len(letters)
        params = (letters, full, cut, delay, extra, order)
        history = [{"l": 1, "t": i, "m": "old"} for i in range(500 if full else 3)]
        first = len(history)
        delivered = set()
        window = weekly.LogWindow()

        def snapshot():
            rows = history[-500:]
            window.snapshot(rows.copy(), True)
            self.assertEqual(window.rows, rows, params)
            expected = Counter(row["m"] for i, row in enumerate(history)
                               if i >= first and i not in delivered)
            actual = Counter(r["m"] for r in window.owed if r and r["m"] != "old")
            self.assertEqual(actual, expected, params)

        def push(index):
            window.push(history[index].copy())
            delivered.add(index)

        snapshot()
        history.extend({"l": 1, "m": text, "t": 777} for text in letters)
        snapshot()
        for i in range(first, first + cut):
            push(i)
        for _ in range(delay):
            snapshot()
        history.append({"l": 1, "m": extra, "t": 777})
        if order == "before":
            push(first + length)
        snapshot()
        for i in range(first + cut, first + length):
            push(i)
            snapshot()
        if order == "after":
            push(first + length)
        snapshot()


for index, value in enumerate((None, "", "auto", "192.0.2.1:0001", [], False, 5555, "192.0.2.2:5555")):
    setattr(Tests, f"test_invalid_runtime_device_{index}", partialmethod(Tests.invalid_runtime_device, value))


for refresh in (4, 6):
    for count, duplicate in ((1, False), (2, False), (4, False), (4, True)):
        for delay in (1, 3):
            setattr(Tests, f"test_zero_{refresh}_{count}_{delay}_{duplicate}",
                    partialmethod(Tests.delayed_restore, refresh, count, delay, duplicate))
    for count in (2, 4, 9):
        setattr(Tests, f"test_all_{refresh}_{count}",
                partialmethod(Tests.delayed_restore, refresh, count, 1, False, count))
    for count in (2, 4, 9):
        for cut in range(1, count):
            setattr(Tests, f"test_split_restore_{refresh}_{count}_{cut}",
                    partialmethod(Tests.split_restore, refresh, count, cut))


if __name__ == "__main__":
    unittest.main()
