import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app import api, pages
from app.services import DuplicateChange, ServiceError


class DropQueryString(logging.Filter):
    """Someone may type a plaintiff's name into search, so keep queries out of access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, path, version, status = record.args
            record.args = (client, method, str(path).split("?")[0], version, status)
        return True


logging.getLogger("uvicorn.access").addFilter(DropQueryString())

app = FastAPI(
    title="Counsel Change Tracker",
    description="Demo API. All data is fake.",
)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
app.include_router(api.router)
app.include_router(pages.router)


@app.exception_handler(ServiceError)
def service_error(_request: Request, error: ServiceError) -> JSONResponse:
    body = {"detail": str(error)}
    if isinstance(error, DuplicateChange):
        body["existing_change_id"] = error.existing_change_id
    return JSONResponse(body, status_code=error.status_code)
