# async_queue.py

try:
    import uasyncio as asyncio
except ImportError:
    import asyncio

class Queue:
    def __init__(self, maxsize=0):
        self._maxsize = maxsize
        self._items = []
        self._evput = asyncio.Event()
        self._evget = asyncio.Event()

    def full(self):
        return self._maxsize > 0 and len(self._items) >= self._maxsize

    def empty(self):
        return not self._items

    def qsize(self):
        return len(self._items)

    async def get(self):
        while self.empty():
            self._evget.clear()
            await self._evput.wait()
        res = self._items.pop(0)
        self._evget.set()
        return res

    def get_nowait(self):
        if self.empty():
            raise IndexError
        res = self._items.pop(0)
        self._evget.set()
        return res

    async def put(self, val):
        while self.full():
            self._evput.clear()
            await self._evget.wait()
        self._items.append(val)
        self._evput.set()

    def put_nowait(self, val):
        if self.full():
            raise IndexError
        self._items.append(val)
        self._evput.set()