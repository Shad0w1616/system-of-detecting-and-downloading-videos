from asgiref.sync import async_to_sync
from django.test import SimpleTestCase
from .streaming import AsyncStream


class StreamingTests(SimpleTestCase):
    def test_asgi_stream_reads_lazily_and_closes_on_disconnect(self):
        chunks = []
        closed = []
        def source():
            try:
                for index in range(100):
                    chunks.append(index)
                    yield b'x' * 1024
            finally:
                closed.append(True)
        async def read_one():
            stream = AsyncStream(source())
            iterator = stream.__aiter__()
            self.assertEqual(await iterator.__anext__(), b'x' * 1024)
            self.assertEqual(chunks, [0])
            await iterator.aclose()
        async_to_sync(read_one)()
        self.assertEqual(closed, [True])

    def test_asgi_stream_finishes_without_buffering_conversion(self):
        async def consume():
            return [block async for block in AsyncStream(iter([b'a', b'b']))]
        self.assertEqual(async_to_sync(consume)(), [b'a', b'b'])
