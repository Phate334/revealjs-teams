"""FastAPI composition root."""

from fastapi import FastAPI

from .api import commands, projects, resources, web
from .worker import lifespan

app = FastAPI(title="Reveal.js Teams", version="0.1.0", lifespan=lifespan)
for router in (projects.router, commands.router, resources.router, web.router):
    app.include_router(router)
