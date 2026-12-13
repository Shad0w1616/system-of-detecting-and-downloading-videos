"""Keep synchronous upstream/CSV iterators streaming under ASGI as well as WSGI."""
from asgiref.sync import sync_to_async
from django.core.handlers.asgi import ASGIRequest


class AsyncStream:
    def __init__(self, source):
        self.source = source
        self.iterator = iter(source)

    def next_chunk(self):
        try:
            return True, next(self.iterator)
        except StopIteration:
            return False, None

    async def __aiter__(self):
        try:
            while True:
                available, block = await sync_to_async(self.next_chunk)()
                if not available:
                    break
                yield block
        finally:
            await sync_to_async(self.close)()

    def close(self):
        close = getattr(self.iterator, 'close', None)
        if close:
            close()
        if self.source is not self.iterator:
            close = getattr(self.source, 'close', None)
            if close:
                close()


def stream_for_request(request, source):
    # Otherwise Django adapts a sync iterator by collecting the entire movie/CSV.
    return AsyncStream(source) if isinstance(request, ASGIRequest) else source
