"""Local YAB activity audit. CLI is read-only. See references/activity-news.md."""
import argparse
import ipaddress
import json
import math
import os
import signal
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from websockets.sync.client import connect

INIT = "--------Initializing All Data----------"
START = "Starting YAB..."
STOP = "Stop requested by user"
RETURN = "all activities finished, return to main page"
OFF = {"running": False, "button": "启动", "current": "", "waiting": []}
TOPICS = ("ConfigArg", "EventConfig", "Log", "State")
POLL = 2
SETTLE = 0.5
CONTROL_TIMEOUT = 20
IO_TIMEOUT = 5


class Unsafe(RuntimeError):
    pass


def require(condition, reason):
    if not condition:
        raise Unsafe(reason)


def address(cfg):
    host, port = cfg["adbIP"], cfg["adbPort"]
    if cfg["server"] not in ("官服", "B服", "国际服", "国际服青少年", "韩国ONE", "日服"):
        return None
    return network_address(host, port)


def network_address(host, port):
    try:
        if str(ipaddress.IPv4Address(host)) == host and str(int(port)) == port and 0 < int(port) <= 65535:
            return f"{host}:{port}"
    except (ValueError, TypeError):
        pass
    return None


RUN_FIELDS = {"mode", "run_id", "started_at", "ended_at", "exit_code"}


def stopped(state):
    state = {k: v for k, v in state.items() if k not in RUN_FIELDS}
    return state == OFF or state == dict(OFF, runtime_device=None)


def validate_state(state):
    if RUN_FIELDS.intersection(state):
        require(RUN_FIELDS <= state.keys() and "runtime_device" in state, "运行信息不完整")
        if state["run_id"] is None:
            require(stopped(state) and all(state[k] is None for k in RUN_FIELDS), "未运行状态异常")
        else:
            start, end = state["started_at"], state["ended_at"]
            require(isinstance(state["run_id"], str) and state["run_id"].strip()
                    and state["mode"] in ("scheduler", "single")
                    and type(start) in (int, float) and math.isfinite(start) and start > 0,
                    "运行编号、模式或时间异常")
            if state["running"]:
                require(end is None and state["exit_code"] is None, "运行中已有终态")
            else:
                require(type(end) in (int, float) and math.isfinite(end) and end >= start
                        and type(state["exit_code"]) is int, "退出证据不完整")
    require(type(state["running"]) is bool and isinstance(state["waiting"], list)
            and all(isinstance(name, str) for name in state["waiting"])
            and isinstance(state["current"], str)
            and (state["button"] == "停止" if state["running"] else stopped(state)),
            "状态字段矛盾")
    serial = state.get("runtime_device")
    if serial is not None:
        require(isinstance(serial, str), "运行设备格式异常")
        host, _, port = serial.partition(":")
        require(network_address(host, port) == serial,
                "运行设备不是规范的网络地址")


def connected(msg):
    if msg.startswith("Device connected: "):
        return msg.removeprefix("Device connected: ")
    if msg.startswith("Device [ ") and msg.endswith(" ] is online."):
        return msg.removeprefix("Device [ ").removesuffix(" ] is online.")
    return None


def evidence(log):
    """Only use visible evidence since the most recent initialization or stop."""
    kind, returned, serial = "未知", 0, None
    # Older runs may include legitimate device changes. Ignore the entire prefix.
    boundary = next((i for i in range(len(log) - 1, -1, -1) if log[i]["m"] in (INIT, STOP)), -1)
    for entry in log[boundary + 1:]:
        msg = entry["m"]
        if (found := connected(msg)) is not None:
            require(serial in (None, found), "同一运行出现矛盾的设备记录")
            serial = found
        elif msg.startswith("Run task: "):
            kind, returned = "单次", 0
        elif msg in (START, "Scheduler : {", "-------------- Start Scheduler ----------------"):
            kind, returned = "调度", 0
        elif msg == RETURN and kind != "单次":
            kind, returned = "调度", entry["t"]
    return kind, returned, serial


def safe_window(events):
    now = time.time()
    for event in events:
        tick = event["next_tick"]
        require(type(event["enabled"]) is bool and type(tick) in (int, float) and math.isfinite(tick),
                "调度时间未知")
        if event["enabled"] and (tick <= now + 10 or event["event_name"] == "暂无任务"):
            return False
    return bool(events)


def idle(row):
    state, log, cfg, events = row["State"], row["Log"], row["ConfigArg"], row["EventConfig"]
    kind, returned, _ = evidence(log)
    if not row["serial"] or row["serial"] != row["device"]:
        return False
    if not state["running"] or kind != "调度" or state["current"] != "暂无任务" or state["waiting"] or not returned:
        return False
    # heartbeat emits 暂无任务 BEFORE to_main_page and the final resource read.
    now = time.time()
    if returned < state.get("started_at", 0):
        return False
    if not returned <= cfg["pyroxene"]["time"] <= now or not log[-1]["t"] <= now - 3:
        return False
    if cfg["then"] == "关闭游戏":
        if [e["m"] for e in log[-2:]] != ["-- YAB Close Game --", "Close Current App"]:
            return False
    elif cfg["then"] != "无动作":
        return False
    # Close Current App is emitted before app_stop. Only worker cleanup establishes quiescence.
    return safe_window(events)


def overlap_size(left, right):
    """Longest exact suffix/prefix match, including timestamp, level and multiplicity."""
    for size in range(min(len(left), len(right)), 0, -1):
        if left[-size] == right[0] and left[-size:] == right[:size]:
            return size
    return 0


class LogWindow:
    """Authoritative cache order, plus one possible delivery per snapshot-only row."""

    def __init__(self):
        self.rows = None
        self.owed = []
        self.initial = 0
        self.added = []

    def snapshot(self, rows, verify):
        if self.rows is None:
            self.rows = rows
            self.owed = rows.copy()
            self.initial = len(rows)
            return rows

        overlap = overlap_size(self.rows, rows)
        if verify and self.rows:
            if not overlap:
                # A whole window can roll out between subscriptions. Only a
                # continuous stream of pushes can bridge that loss of history.
                bridge = (self.rows + self.added)[-500:]
                linked = overlap_size(bridge, rows)
                require(linked and len(rows) == 500 and len(self.added) >= linked,
                        "运行日志断档，无法沿用设备证据")
                self.rows, self.owed = bridge, [None] * len(bridge)
                self.added, self.initial, overlap = [], 0, linked
            require(overlap == len(self.rows) or len(rows) == 500, "日志窗口异常缩短，运行日志断档")

        # A fresh push can overtake a delayed one. Validate the ordered cache
        # separately from delivery order, accounting for each occurrence once.
        fresh = rows[overlap:]
        owed = fresh.copy()
        for entry in self.added:
            if entry in owed:
                owed[owed.index(entry)] = None
            elif verify:
                raise Unsafe("推送在快照中缺失，运行日志断档")
        self.initial = max(0, self.initial - (len(self.rows) - overlap))
        self.owed = (self.owed[-overlap:] if overlap else []) + owed
        self.rows = rows
        self.added = []
        return [entry for entry in owed if entry is not None]

    def push(self, entry):
        if entry in self.owed:
            index = self.owed.index(entry)
            self.owed[index] = None
            # Pre-subscription history need never be broadcast. A matching
            # occurrence may be new: show it provisionally, never as an anchor.
            return False, index < self.initial
        self.added = (self.added + [entry])[-500:]
        return True, True


class Session:
    """One connection for all snapshots and writes. Never reconnect or retry a write."""

    def __init__(self, ws):
        self.ws = ws
        self.seq = 0
        self.data = {}
        self.changes = []
        self.runtime_protocol = None
        self.identity_protocol = None
        self.proofs = {}
        self.bindings = {}  # directory -> binding observations before the next read barrier
        self.logs = {}
        self.scan = None
        self.receive({"Meta", "ConfigScan"})
        self.dirs = list(self.scan)
        self.topics = [f"{key}:{d}" for d in self.dirs for key in TOPICS]

    def check_scan(self, entries):
        # Validate every frame before indexing: duplicate directories must not
        # disappear in a dict, and a later snapshot cannot undo a bad scan.
        require(isinstance(entries, list) and entries, "配置清单为空或不可读")
        names = {}
        seen = set()
        for entry in entries:
            require(isinstance(entry, dict) and set(entry) == {"dir", "name"}
                    and all(isinstance(v, str) and v.strip() for v in entry.values()),
                    "配置清单含错误或未知字段")
            directory = entry["dir"]
            require(directory.casefold() not in seen, "配置目录重复")
            seen.add(directory.casefold())
            names[directory] = entry["name"]
        if self.scan is None:
            self.scan = names
        require(names.keys() == self.scan.keys(), "配置目录变化")
        return names

    def log_snapshot(self, topic, value):
        window = self.logs.setdefault(topic, LogWindow())
        active = bool(self.proofs.get(topic))
        fresh = window.snapshot(value, active)
        if active:
            self.track_device(topic, fresh)
        else:
            self.proofs[topic] = evidence(value)[2]

    def log_push(self, topic, entry):
        fresh, visible = self.logs[topic].push(entry)
        if fresh:
            self.track_device(topic, [entry])
        elif serial := self.proofs.get(topic):
            require(entry["m"] not in (INIT, STOP) and connected(entry["m"]) in (None, serial),
                    "日志重叠期间检测到外部启停或设备冲突")
        if visible:
            self.data[topic] = (self.data[topic] + [entry])[-500:]

    def track_device(self, topic, delta):
        serial = self.proofs.get(topic)
        for entry in delta:
            msg = entry["m"]
            if msg in (INIT, STOP):
                if msg == INIT and serial:
                    raise Unsafe("运行已重新初始化，原设备证据失效")
                serial = None
            elif (found := connected(msg)) is not None:
                require(serial in (None, found), "同一运行出现矛盾的设备记录")
                serial = found
        self.proofs[topic] = serial

    def receive(self, pending, reply=None):
        end = time.monotonic() + IO_TIMEOUT
        while reply or pending:
            remaining = end - time.monotonic()
            require(remaining > 0, "等待回执或快照超时")
            msg = json.loads(self.ws.recv(timeout=remaining))
            t = msg["t"]
            if "i" in msg:
                if msg["i"] != self.seq:
                    continue
                require(t == reply and msg["e"] is None and "r" in msg and not pending,
                        "请求失败或快照不完整")
                return msg["r"]
            require(not msg.get("e"), "订阅读取失败")
            op, v = msg["o"], msg["v"]
            if op == "add" and t.startswith("Log:"):
                self.log_push(t, v)
            elif op == "full":
                if t == "ConfigScan":
                    v = self.check_scan(v)
                elif t.startswith("Log:"):
                    self.log_snapshot(t, v)
                elif t.startswith("ConfigArg:"):
                    directory = t.partition(":")[2]
                    state = self.data.get("State:" + directory)
                    # The very first binding can arrive before the first state.
                    # Keep it even if another full frame immediately replaces it.
                    if state is None or state["running"]:
                        bound = address(v)
                        if state is not None:
                            actual = state.get("runtime_device", self.proofs.get("Log:" + directory))
                            require(actual is None or bound == actual, "运行配置的绑定与实际设备不一致")
                        self.bindings.setdefault(directory, set()).add(bound)
                elif t.startswith("State:"):
                    validate_state(v)
                    identity = "run_id" in v
                    require(self.identity_protocol in (None, identity), "运行编号协议变化")
                    self.identity_protocol = identity
                    modern = "runtime_device" in v
                    require(self.runtime_protocol in (None, modern), "运行设备协议变化")
                    self.runtime_protocol = modern
                    old = self.data.get(t)
                    if modern and old and old["running"] and v["running"] and old["runtime_device"]:
                        require(v["runtime_device"] == old["runtime_device"] or
                                (v["current"] == "正在停止" and v["runtime_device"] is None),
                                "运行设备证据变化")
                pending.discard(t)
                if t in self.data and v != self.data[t]:
                    self.changes.append((t, v))
                self.data[t] = v
            else:
                raise Unsafe("收到未知状态或服务变化")

    def rpc(self, topic, fn, pending=None, params=None):
        self.seq += 1
        self.ws.send(json.dumps({"t": topic, "o": "rpc", "f": fn, "v": params or {}, "i": self.seq}))
        return self.receive(pending or set(), topic)

    def refresh(self):
        # Hub handles messages serially. A separate read reply follows the subscriptions.
        topics = ["ConfigScan", *self.topics]
        for topic in topics:
            self.ws.send(json.dumps({"t": topic, "o": "sub"}))
        self.rpc("Meta", "webui_get", set(topics))
        require(self.data["Meta"]["ocr_ready"] is True, "服务未就绪")
        rows = {}
        for d in self.dirs:
            row = rows[d] = {k: self.data[f"{k}:{d}"] for k in TOPICS}
            st = row["State"]
            kind, _, serial = evidence(row["Log"])
            if self.identity_protocol and st["running"]:
                claimed = "调度" if st["mode"] == "scheduler" else "单次"
                require(kind in ("未知", claimed), "运行模式与日志矛盾")
                kind = claimed
            row["mode"] = kind if st["running"] else "已停"
            row["device"] = address(row["ConfigArg"])
            row["server"] = row["ConfigArg"]["server"]
            topic = f"Log:{d}"
            if not st["running"]:
                self.proofs.pop(topic, None)
            proof = self.proofs.get(topic)
            row["serial"] = st.get("runtime_device", proof)
            if not self.runtime_protocol and st["running"] and serial:
                require(serial == proof, "日志与当前设备证据不一致")
            bindings = self.bindings.pop(d, set())
            if row["serial"]:
                require(all(bound == row["serial"] for bound in bindings), "运行配置的绑定与实际设备不一致")
                require(serial in (None, row["serial"]) and proof in (None, row["serial"]),
                        "日志与当前设备证据不一致")
                # Require continuous logs even when the initial window lacked a connect line.
                self.proofs[topic] = row["serial"]
            row["idle_evidence"] = idle(row)
        return rows


def summary(rows):
    return {d: {k: row[k] for k in ("State", "mode", "server", "device", "serial", "idle_evidence")}
            for d, row in rows.items()}


def local(port):
    base = f"127.0.0.1:{int(port)}"
    return connect(f"ws://{base}/api/ws", origin=f"http://{base}", proxy=None,
                   open_timeout=IO_TIMEOUT, close_timeout=2)


class Audit:
    def __init__(self, session, profile, device, record):
        self.session, self.profile, self.device, self.record = session, profile, device, record
        self.state = "State:" + profile
        self.previous = None
        self.owned = False
        self.baseline = None
        self.protected = None
        self.takeover = False
        self.read_failed = False
        self.expected = None
        self.attempted = False

    def detect_takeover(self):
        changed = []
        previous = self.protected.copy()
        for topic, value in self.session.changes:
            key, _, config = topic.partition(":")
            if topic == "ConfigScan":
                if value[self.profile] != self.session.scan[self.profile]:
                    changed.append({"topic": topic})
            elif config == self.profile and key in ("ConfigArg", "EventConfig"):
                change = {"topic": topic}
                if key == "EventConfig":
                    change["enabled"] = [e["enabled"] for e in value]
                else:
                    change["fields"] = sorted(k for k in previous[key].keys() | value.keys()
                                              if previous[key].get(k) != value.get(k))
                previous[key] = value
                changed.append(change)
        if changed:
            self.takeover = True
            self.record("接管告警", changes=changed)
            print("检测到配置或计划接管，停止实机，不自动启动，请核对调度。", file=sys.stderr)
            raise Unsafe("停止期间发生配置或计划变动，按接管处理")

    def read(self):
        try:
            return self._read()
        except Exception:
            # A failed read cannot be retried implicitly by the cleanup path.
            self.read_failed = True
            raise

    def _read(self):
        require(not self.read_failed, "本轮读取已失败，停止操作")
        rows = self.session.refresh()
        if self.protected is not None:
            self.detect_takeover()
        view = summary(rows)
        if self.previous != view:
            self.record("状态", profiles=view)
            self.previous = view
        require(self.profile in rows, "没有完全匹配的配置目录")
        row = rows[self.profile]
        if self.session.identity_protocol:
            for state in [v for t, v in self.session.changes if t == self.state] + [row["State"]]:
                key = state["run_id"], state["mode"], state["started_at"]
                if self.expected is None:
                    self.expected = key
                require(key == self.expected, "运行已被接管")
        for d, item in rows.items():
            if item["State"]["running"]:
                require(item["device"] and item["serial"] in (None, item["device"]),
                        "运行设备不明或与绑定不符")
                if d != self.profile:
                    require(item["device"] != self.device, "其他配置占用目标")
                    require(item["mode"] != "未知" and item["serial"] == item["device"],
                            "无法排除其他运行配置实际占用目标")
        require(row["device"] and row["device"] == self.device, "设备绑定不符")
        cfg = row["ConfigArg"]
        require(cfg["name"] == self.session.scan[self.profile], "目标配置与清单名称不符")
        identity = (cfg["name"], cfg["server"], cfg["then"], self.device)
        require(identity == getattr(self, "identity", identity), "目标配置变化")
        self.identity = identity
        for topic, value in self.session.changes:
            require(topic != "Meta", "检测到服务变化")
            if topic == "ConfigScan":
                require(value[self.profile] == self.session.scan[self.profile], "目标配置名称变化")
            if topic == "ConfigArg:" + self.profile:
                require((value["name"], value["server"], value["then"], address(value)) == identity,
                        "设备或配置身份变化")
            if topic.startswith("State:") and value["running"] and "runtime_device" in value:
                actual = value["runtime_device"]
                if topic == self.state:
                    require(actual == self.device or
                            (actual is None and value["current"] in ("初始化", "正在停止")),
                            "目标设备推送与预期不符")
                else:
                    require(actual and actual == rows[topic.partition(":")[2]]["device"] != self.device,
                            "其他配置运行设备变化")
            if topic.startswith("State:") and topic != self.state and value["running"]:
                other = rows[topic.split(":", 1)[1]]
                require(other["serial"] and other["serial"] == other["device"] != self.device,
                        "其他配置可能占用设备")
        return row

    def wait(self, timeout):
        deadline = time.monotonic() + timeout
        first = self.read()
        mode = first["mode"]
        if first["State"]["running"]:
            require(first["serial"] == self.device, "无法证实目标当前运行设备，禁止临停")
        while True:
            row = self.read()
            require(time.monotonic() < deadline, "等待自然结束或确认空闲超时")
            st = row["State"]
            if any(t == self.state and v["current"] in ("初始化", "正在停止")
                   for t, v in self.session.changes):
                raise Unsafe("检测到外部启停")
            if not st["running"]:
                require(mode in ("已停", "单次"), "原调度自行结束或被接管")
                self.baseline = row
                self.session.changes.clear()
                return
            require(row["serial"] == self.device, "目标运行设备证据已失效")
            require(mode != "已停" and st["current"] != "正在停止"
                    and not any(t == self.state and not v["running"] for t, v in self.session.changes),
                    "检测到人工接管")
            if mode == "未知":
                mode = row["mode"]
            require(row["mode"] in ("未知", mode), "运行类型变化")
            self.session.changes.clear()
            if mode == "调度" and idle(row):
                time.sleep(POLL)
                again = self.read()
                if again == row and not self.session.changes and idle(again):
                    require(time.monotonic() < deadline, "临停前已超时")
                    with defer_interrupt():
                        self.stop(row)
                    return
            else:
                time.sleep(POLL)

    def control(self, action):
        self.record("请求", action=action, profile=self.profile, id=self.session.seq + 1)
        if self.expected is None:
            require(self.session.rpc(self.state, action) is None, "控制回执异常")
        else:
            old = self.expected[0]
            result = self.session.rpc(self.state, action, params={"run_id": old})
            if action == "stop":
                require(result == old, "临停回执不属于原运行")
            else:
                require(isinstance(result, str) and result.strip() and result != old, "未确认新运行")
                self.restored_id = result
                self.expected = None
        self.record("回执", action=action, id=self.session.seq)

    def stop(self, before):
        self.record("空闲复核", returned=evidence(before["Log"])[1],
                    resource_read=before["ConfigArg"]["pyroxene"]["time"], last=before["Log"][-1]["t"],
                    next_due=min((e["next_tick"] for e in before["EventConfig"] if e["enabled"]), default=None))
        self.protected = before
        self.control("stop")
        end = time.monotonic() + CONTROL_TIMEOUT
        while True:
            row = self.read()
            states = [v for t, v in self.session.changes if t == self.state]
            require(all(stopped(v) or v["current"] == "正在停止" for v in states),
                    "临停期间有新任务或用户接管")
            if stopped(row["State"]):
                require(self.expected is None or row["State"]["exit_code"] == 130, "未确认临停退出码")
                log = row["Log"]
                require(states and states[0]["current"] == "正在停止" and stopped(states[-1])
                        and log and log[-1]["m"] == STOP and log[:-1] == before["Log"][-499:]
                        and row["ConfigArg"] == before["ConfigArg"]
                        and row["EventConfig"] == before["EventConfig"],
                        "无法确认是本轮停机，需人工核查")
                self.baseline = row
                self.owned = True
                self.session.changes.clear()
                self.record("已确认本轮停止", stop_time=log[-1]["t"])
                require(safe_window(row["EventConfig"]), "停稳时任务已到期或进入保护期")
                return
            require(time.monotonic() < end, "停止结果不明")
            time.sleep(SETTLE)

    def confirm_off(self):
        require(not self.takeover, "已接管，不再干预")
        row = self.read()
        if row["mode"] == "调度":
            raise Unsafe("调度已由外部启动，不重复启动")
        require(stopped(row["State"]), "已运行或用户接管，不重复启动")
        require(row == self.baseline and not any(t.endswith(":" + self.profile)
                                                for t, _ in self.session.changes),
                "检测到接管、配置或日志变化，停止操作")
        return row

    def check(self):
        row = self.confirm_off()
        if self.owned:
            require(safe_window(row["EventConfig"]), "任务已到期或进入保护期，退出实机并复核恢复")
        return self.device

    def restore(self):
        require(self.owned and not self.attempted, "没有恢复权或已经尝试")
        self.attempted = True
        self.confirm_off()
        self.protected = None
        self.control("start")
        end = time.monotonic() + 60
        while True:
            row = self.read()
            require(self.expected is None or self.expected[:2] == (self.restored_id, "scheduler"),
                    "恢复回执与实际运行不符")
            require(row["State"]["running"] and row["State"]["current"] != "正在停止"
                    and row["mode"] != "单次", "恢复失败或用户接管")
            if row["mode"] == "调度" and any(e["m"] == START and e["t"] >= max(row["State"].get("started_at", 0), self.baseline["Log"][-1]["t"])
                                           for e in row["Log"]):
                require(row["serial"] == self.device, "启动后未确认运行设备")
                time.sleep(SETTLE)
                again = self.read()
                require(again["mode"] == "调度" and again["serial"] == self.device
                        and again["State"]["current"] != "正在停止"
                        and not any(t == self.state and (not v["running"] or v["current"] == "正在停止")
                                    for t, v in self.session.changes), "启动后退出或被接管")
                self.record("已恢复调度")
                return
            require(time.monotonic() < end, "启动后未确认调度运行")
            time.sleep(SETTLE)


@contextmanager
def defer_interrupt():
    """Finish the short ownership transition even when Ctrl+C is pressed."""
    pending = []
    previous = signal.signal(signal.SIGINT, lambda *_: pending.append(True))
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
    if pending:
        raise KeyboardInterrupt


@contextmanager
def weekly(*, profile, device, authorized=False, port=22267, timeout=1800):
    """Main thread only. Call the yielded check immediately before every device action."""
    require(authorized is True and math.isfinite(timeout) and timeout > 0, "需明确周检授权及有效超时")
    folder = Path.home() / ".cache" / "yab-weekly"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}.jsonl"
    print(f"周检记录 {path}", file=sys.stderr, flush=True)
    with path.open("x", encoding="utf-8") as journal, (folder / "weekly.lock").open("a+b") as lock:
        audit = None
        sent = None
        failures = []

        def record(stage, **data):
            nonlocal sent
            try:
                journal.write(json.dumps(dict(time=time.time(), stage=stage, **data), ensure_ascii=False) + "\n")
                journal.flush()
                os.fsync(journal.fileno())
            except OSError:
                # A failed disk must not prevent cleanup after a stop was sent.
                if not sent:
                    raise
                print("记录写入失败，需人工检查", stage, file=sys.stderr)
                failures.append(stage)

            if stage == "请求":
                sent = data["action"]

        record("开始", profile=profile, device=device, port=port)
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with local(port) as ws:
                session = Session(ws)
                record("服务", version=session.data["Meta"]["version"])
                audit = Audit(session, profile, device, record)
                try:
                    audit.wait(timeout)
                    time.sleep(SETTLE)
                    audit.check()
                    record("允许实机")
                    require(not failures, "证据保存失败")
                    yield audit.check
                finally:
                    if audit.read_failed:
                        if sys.exc_info()[0] is None:
                            raise Unsafe("本轮读取已失败，不再自动启动")
                    elif audit.owned:
                        with defer_interrupt():
                            audit.restore()
                    elif audit.baseline is not None:
                        audit.check()
                        record("保持原已停或单次已结束")
            require(not failures, "证据保存失败，需核实恢复状态")
            record("完成")
        except BaseException as exc:
            if sent == "stop" and audit is not None and audit.owned:
                record("本工具尚未恢复原调度", profile=profile)
                print("本轮已临停，工具尚未恢复原调度，请人工核对当前状态。", file=sys.stderr)
            record("异常", last_request=sent, reason=str(exc) if isinstance(exc, Unsafe) else type(exc).__name__)
            if sent and not isinstance(exc, Unsafe):
                print("发生异常，请按本轮记录核对最终状态，不重发控制请求。", file=sys.stderr)
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="只读核对本机配置与状态")
    parser.add_argument("--port", type=int, default=22267)
    with local(parser.parse_args().port) as socket:
        service = Session(socket)
        print(json.dumps({"version": service.data["Meta"]["version"], "profiles": summary(service.refresh())},
                         ensure_ascii=False, indent=2))
