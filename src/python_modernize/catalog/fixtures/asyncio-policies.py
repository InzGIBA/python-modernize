#//@ python: 3.12
import asyncio

asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  #~ asyncio-policies
policy = asyncio.get_event_loop_policy()  #~ asyncio-policies
asyncio.run(main())
