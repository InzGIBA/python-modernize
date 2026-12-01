import asyncio

async def work(loop):
    data = await asyncio.to_thread(read_blocking, path)
    raw = await asyncio.to_thread(read_blocking)
    custom = await loop.run_in_executor(pool, read_blocking)
    return data, raw, custom

def sync(loop):
    loop.run_in_executor(None, read_blocking)
