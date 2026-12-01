#//@ python: 3.14
import asyncio
import inspect

if asyncio.iscoroutinefunction(handler):  #~ asyncio-iscoroutinefunction
    ...
if inspect.iscoroutinefunction(handler):
    ...
