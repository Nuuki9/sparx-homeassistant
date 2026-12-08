"""Read Sparx through an existing Browserless v1 service."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import aiohttp

from .parsing import SparxError, browser_function_url, enrich_record, portal_url_from_message


class SparxClient:
    def __init__(self, session: aiohttp.ClientSession, endpoint: str, code: str) -> None:
        self.session = session
        self.endpoint = browser_function_url(endpoint)
        self.code = code
        self.semaphore = asyncio.Semaphore(2)

    async def _read(self, url: str, mode: str) -> dict:
        async with self.semaphore:
            try:
                async with self.session.post(
                    self.endpoint,
                    json={"code": self.code, "context": {"url": url, "mode": mode}},
                    timeout=aiohttp.ClientTimeout(total=40),
                    allow_redirects=False,
                ) as response:
                    if response.status != 200:
                        raise SparxError(f"The browser service returned HTTP {response.status}")
                    result = await response.json(content_type=None)
            except (TimeoutError, aiohttp.ClientError, ValueError):
                raise SparxError("Could not read the browser service response") from None
        if not isinstance(result, dict) or not result.get("ok"):
            raise SparxError(
                f"Sparx {mode} did not finish loading. Check the parent link and browser service"
            )
        data = result.get("data")
        if not isinstance(data, dict):
            raise SparxError("The browser returned an unexpected data format")
        return data

    async def snapshot(self, portal_message: str) -> dict:
        url = portal_url_from_message(portal_message)
        overview = await self._read(url, "overview")
        now = datetime.now(UTC)

        async def collect(record: dict) -> dict:
            subject_url = self._validated_subject_url(record.pop("subject_url"), url)
            if record.get("progress") is None:
                return {**record, "source": "sparx", "status": "no_current_homework"}
            detail = await self._read(subject_url, record["product"])
            assignment_url = detail.pop("assignment_url", None)
            tasks = None
            if assignment_url:
                tasks = await self._read(self._validated_subject_url(assignment_url, url), "assignment")
                tasks.pop("assignment_url", None)
            return enrich_record(record, detail, tasks, now)

        records = await asyncio.gather(*(collect(record) for record in overview["records"]))
        return {
            "child": overview["child"],
            "homework": records,
            "last_successful_sync": datetime.now(UTC).isoformat(),
        }

    async def overview(self, portal_message: str) -> dict:
        return await self._read(portal_url_from_message(portal_message), "overview")

    @staticmethod
    def _validated_subject_url(candidate: str, original: str) -> str:
        parts = urlsplit(candidate)
        original_query = parse_qs(urlsplit(original).query)
        query = parse_qs(parts.query)
        if (
            parts.scheme != "https"
            or parts.netloc != "parent.sparx-learning.com"
            or not parts.path.startswith("/v1/")
            or query.get("token") != original_query.get("token")
            or query.get("school") != original_query.get("school")
        ):
            raise SparxError("The portal returned an unexpected subject link")
        return candidate


def read_browser_code() -> str:
    """Read on HA's executor, never inside its event loop."""
    return Path(__file__).with_name("browser.js").read_text(encoding="utf-8")
