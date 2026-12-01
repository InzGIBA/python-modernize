#//@ python: 3.11
import asyncio

async def work(loop):
    data = await loop.run_in_executor(None, read_blocking, path)  #~ asyncio-to-thread
    raw = await asyncio.get_running_loop().run_in_executor(None, read_blocking)  #~ asyncio-to-thread
    custom = await loop.run_in_executor(pool, read_blocking)
    return data, raw, custom

def sync(loop):
    loop.run_in_executor(None, read_blocking)
