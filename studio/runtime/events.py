# -*- coding: utf-8 -*-
"""EventHub：进程内事件总线 + SQLite events 表回放。

事件形状：``{"id": int, "at": float, "type": str, "data": dict}``。
- ``publish(type_, data, persist=True)``：persist=True 时写入 events 表（拿到自增 id），
  再推给所有在线订阅者；写库失败不阻塞业务（id=0，只做在线广播）。
- ``open_subscription(last_id=None)``：SSE 连接用；last_id=None 只收新事件，
  last_id=int 时先从 events 表按 id 重放（Last-Event-ID），再无缝接实时队列（按 id 去重）。
"""
from __future__ import annotations

import queue
import threading
import time
from collections import deque

from ..adapters.repos import state_repo


class _Closed:
    pass


CLOSED = _Closed()


class Subscription:
    """一个 SSE 订阅：持有回放缓冲和实时队列，提供带超时的 next_event()。"""

    def __init__(self, hub: "EventHub", q: queue.Queue, replay: list, last_sent: int = 0):
        self._hub = hub
        self._q = q
        self._replay = deque(replay or [])
        self._last_sent = int(last_sent or 0)
        self._closed = False

    def _accept(self, ev: dict):
        ev_id = int(ev.get("id") or 0)
        if ev_id and ev_id <= self._last_sent:
            return None
        if ev_id:
            self._last_sent = ev_id
        return ev

    def next_event(self, timeout=None):
        """返回下一条事件；超时返回 None；连接关闭返回 CLOSED。"""
        while self._replay:
            ev = self._replay.popleft()
            got = self._accept(ev)
            if got is not None:
                return got
        if self._closed:
            return CLOSED
        try:
            ev = self._q.get(timeout=timeout)
        except queue.Empty:
            return None
        if ev is CLOSED:
            return CLOSED
        got = self._accept(ev)
        if got is not None:
            return got
        # 与回放重复的事件：继续等（不递归，循环取）
        return self.next_event(0 if not self._q.empty() else timeout)

    def next_event_nowait(self):
        """非阻塞取一条事件：无事件返回 None（给 async SSE 生成器轮询用，不占线程池线程）。"""
        while True:
            while self._replay:
                ev = self._replay.popleft()
                got = self._accept(ev)
                if got is not None:
                    return got
            if self._closed:
                return CLOSED
            try:
                ev = self._q.get_nowait()
            except queue.Empty:
                return None
            if ev is CLOSED:
                return CLOSED
            got = self._accept(ev)
            if got is not None:
                return got

    def close(self) -> None:
        self._closed = True
        self._hub._unsubscribe(self)


class EventHub:
    def __init__(self, max_queue: int = 2000):
        self._lock = threading.RLock()
        self._subs: set = set()
        self._max_queue = max(64, int(max_queue))

    def publish(self, type_: str, data: dict | None = None, persist: bool = True) -> dict:
        ev = {"id": 0, "at": time.time(), "type": str(type_), "data": data if isinstance(data, dict) else {}}
        if persist:
            try:
                ev["id"] = state_repo.event_append(ev["type"], ev["data"])
            except Exception:
                ev["id"] = 0
        with self._lock:
            for sub in list(self._subs):
                q = sub._q
                try:
                    q.put_nowait(ev)
                except queue.Full:
                    # 慢消费者：丢最旧一条再放，避免把服务端内存撑爆
                    try:
                        q.get_nowait()
                        q.put_nowait(ev)
                    except Exception:
                        pass
        return ev

    def open_subscription(self, last_id=None) -> Subscription:
        q: queue.Queue = queue.Queue(maxsize=self._max_queue)
        sub = Subscription(self, q, [], 0)
        with self._lock:
            replay = []
            if last_id is not None:
                try:
                    replay = state_repo.events_after(int(last_id), 1000)
                except Exception:
                    replay = []
                sub._last_sent = int(last_id)
            sub._replay = deque(
                {"id": int(r["id"]), "at": float(r["at"]), "type": r["type"], "data": r.get("payload") or {}}
                for r in replay
            )
            self._subs.add(sub)
        return sub

    def _unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            self._subs.discard(sub)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def close_all(self) -> None:
        with self._lock:
            subs = list(self._subs)
            self._subs.clear()
        for sub in subs:
            try:
                sub._q.put_nowait(CLOSED)
            except Exception:
                pass


#: 全局事件总线（单进程）
HUB = EventHub()