#//@ python: 3.11
import asyncio

loop = asyncio.get_event_loop()  #~ asyncio-get-event-loop
loop.run_until_complete(work())

async def inside():
    return asyncio.get_running_loop()

async def legacy():
    return asyncio.get_event_loop()
