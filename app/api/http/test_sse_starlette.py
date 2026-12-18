# test_sse.py
import asyncio, uvicorn
from fastapi import FastAPI
from sse_starlette.sse import EventSourceResponse

app = FastAPI()

async def gen():
    yield {"event": "progress", "data": "hello"}
    await asyncio.sleep(0.1)
    yield {"event": "progress", "data": "world"}

@app.get("/stream")
async def stream():
    return EventSourceResponse(gen())

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.1", port=8000)