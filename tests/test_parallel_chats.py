import asyncio
import unittest
from types import SimpleNamespace

from bot import ChatUpdateProcessor


class ParallelChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_chat_preserves_its_order_and_other_chat_can_reply(self):
        processor = ChatUpdateProcessor()
        entered, release, independent = asyncio.Event(), asyncio.Event(), asyncio.Event()
        order = []

        async def slow():
            entered.set()
            await release.wait()
            order.append("first")

        async def following():
            order.append("second")

        async def other():
            independent.set()

        first_chat = SimpleNamespace(effective_chat=SimpleNamespace(id=1))
        other_chat = SimpleNamespace(effective_chat=SimpleNamespace(id=2))
        a = asyncio.create_task(processor.process_update(first_chat, slow()))
        await entered.wait()
        b = asyncio.create_task(processor.process_update(first_chat, following()))
        c = asyncio.create_task(processor.process_update(other_chat, other()))
        try:
            await asyncio.wait_for(independent.wait(), 1)
            self.assertEqual(order, [])
        finally:
            release.set()
            await asyncio.gather(a, b, c)
        self.assertEqual(order, ["first", "second"])
