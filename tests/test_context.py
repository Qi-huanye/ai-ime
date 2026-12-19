import socket
import unittest
from unittest.mock import Mock

from context.hyprland import Events, identify
from context.session import Session, Grant, Scope
from eval.phase4 import prepare


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.
        self.s = Session(clock=lambda: self.now)
        self.scope = Scope("editor", "window", "box", "chat")
        self.grant = Grant("editor", True, True, True)

    def begin(self, current="我说的是"):
        return self.s.begin(self.scope, self.grant, current, sensitive=False)

    def test_default_deny_and_revoke(self):
        for grant, sensitive in ((None, False), (Grant("editor"), False), (Grant("other", True), False),
                                 (self.grant, True), (self.grant, None)):
            old = self.begin()
            self.s.collect(old, message=lambda: "上条消息")
            ticket = self.s.begin(self.scope, grant, "隐私", sensitive=sensitive)
            self.assertIsNone(ticket)
            self.assertIsNone(self.s.prefix(old))
            self.assertFalse(self.s.previous or self.s.current)
            self.s.collect(ticket, message=self.fail, topic=self.fail)
            self.assertEqual(self.s.rank(ticket, None, [])["winner"], 0)

    def test_timeout(self):
        ticket = self.begin()
        self.s.collect(ticket, message=lambda: "正在修电路")
        self.now += 5
        self.assertIsNone(self.s.prefix(ticket))
        self.assertFalse(self.s.current or self.s.previous)

    def test_weak_context_and_fallback(self):
        ticket = self.begin()
        self.s.collect(ticket, message=lambda: "电池是多少伏？", topic=self.fail)
        self.assertEqual(self.s.prefix(ticket), "电池是多少伏，我说的是")
        ticket = self.begin("前一段\n你好")
        self.s.collect(ticket, message=lambda: None, topic=lambda: "电子")
        self.assertEqual(self.s.prefix(ticket), "电子，你好")
        ticket = self.s.begin(self.scope, Grant("editor", True), "你好", sensitive=False)
        self.s.collect(ticket, message=self.fail, topic=self.fail)
        self.assertEqual(self.s.prefix(ticket), "你好")

    def test_conflicts_and_unknown_room(self):
        ticket = self.begin("传进去的指针必须")
        self.s.collect(ticket, message=self.fail, topic=self.fail)
        self.assertEqual(self.s.prefix(ticket), "传进去的指针必须")
        ticket = self.s.begin(Scope("editor", "w", "f"), self.grant, "这里", sensitive=False)
        self.s.collect(ticket, message=self.fail, topic=self.fail)
        self.assertEqual(self.s.prefix(ticket), "这里")

    def test_callback_after_switch(self):
        ticket = self.begin()
        for scope in (Scope("editor", "window", "box", "other"), Scope("editor", "new", "box", "chat"),
                      Scope("editor", "window", "next", "chat"), self.scope):
            def delayed():
                self.latest = self.s.begin(scope, self.grant, "新输入", sensitive=False)
                return "旧输入"
            self.s.collect(ticket, message=delayed)
            self.assertIsNone(self.s.prefix(ticket))
            self.assertEqual(self.s.rank(ticket, None, [])["winner"], 0)
            ticket = self.latest
            self.assertEqual(self.s.prefix(ticket), "新输入")

    def test_focus_lost_during_inference(self):
        worker = Mock()
        worker.rank.return_value = {"winner": 1}
        ticket = self.begin()
        result = self.s.rank(ticket, worker, [], unchanged=Mock(side_effect=[True, False]))
        self.assertEqual(result["winner"], 0)
        self.assertIsNone(self.s.prefix(ticket))
        worker.rank.side_effect = lambda *a, **kw: self.begin("刚打的")
        self.assertEqual(self.s.rank(self.begin(), worker, [])["winner"], 0)
        self.assertEqual(self.s.current, "刚打的")

    def test_no_label_or_prior_window_in_prefix(self):
        row = dict(app="editor", prefix="这是", prior_window_topic="上个窗口", target="秘密")
        self.assertEqual(prepare({"a": row}, True)["a"]["prefix"], "这是")


class DesktopTests(unittest.TestCase):
    def test_no_raw_title(self):
        data = {"address": "0xa", "pid": 42, "class": "chat", "title": "原始标题"}
        self.assertIsNone(identify(data, "chat", 41, {}))
        self.assertIsNone(identify(data, "unknown", 42, {}))
        self.assertEqual(identify(data, "chat", 42, {}).topic, "")
        self.assertEqual(identify(data, "chat", 42, {"原始标题": "工作"}).topic, "工作")
        self.assertIsNone(identify(dict(data, title="无痕窗口"), "chat", 42, {}))

    def test_event_payload_and_disconnect(self):
        event = Events.__new__(Events)
        event.sock, other = socket.socketpair()
        self.addCleanup(event.close)
        self.addCleanup(other.close)
        event.partial = False
        event.sock.setblocking(False)
        other.sendall(b"activewindow>>private\nwindowtitle>>partial")
        self.assertEqual(event.drain(), {"activewindow", "fragment"})
        other.sendall(b"rest\nwindowtitlev2>>other,private\n")
        self.assertEqual(event.drain(), {"windowtitlev2"})
        other.close()
        self.assertEqual(event.drain(), {"disconnected"})
