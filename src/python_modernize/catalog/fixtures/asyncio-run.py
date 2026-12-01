#//@ python: 3.11
import asyncio

def main() -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(work())  #~ asyncio-run
    finally:
        loop.close()

def reused() -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(work())  #~ asyncio-run
    loop.close()
