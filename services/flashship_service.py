"""Flashship fulfillment service adapter."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import requests
from django.conf import settings


@dataclass(frozen=True)
class FlashshipSubmitResult:
    external_submission_id: str
    raw_response: dict[str, Any]


class FlashshipServiceError(Exception):
    """Raised when sending data to Flashship fails."""


class FlashshipManager:
    """Submit prepared fulfillment payload to Flashship API."""

    def __init__(self) -> None:
        self.api_url: str = getattr(settings, "FLASHSHIP_API_URL", "").strip()
        self.api_key: str = getattr(settings, "FLASHSHIP_API_KEY", "").strip()
        self.timeout_seconds: int = int(getattr(settings, "FLASHSHIP_TIMEOUT_SECONDS", 30))

    def submit_payload(self, payload: dict[str, Any]) -> FlashshipSubmitResult:
        """
        Send payload to Flashship.

        If API URL is not configured, return a mocked success result so
        local/dev environments can test the full flow offline.
        """
        if not self.api_url:
            external_id = f"flashship-local-{uuid.uuid4().hex[:10]}"
            return FlashshipSubmitResult(
                external_submission_id=external_id,
                raw_response={
                    "status": "mocked_success",
                    "external_submission_id": external_id,
                    "message": "FLASHSHIP_API_URL not configured; local mocked response.",
                },
            )

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            response = requests.post(
                self.api_url,
                json=payload,
                headers=headers,
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as exc:
            raise FlashshipServiceError(f"Flashship request error: {exc}") from exc

        try:
            response_data = response.json()
        except Exception:
            response_data = {"raw_text": response.text}

        if response.status_code >= 400:
            raise FlashshipServiceError(
                f"Flashship returned HTTP {response.status_code}: {response_data}"
            )

        external_id = str(
            response_data.get("submission_id")
            or response_data.get("id")
            or response_data.get("external_submission_id")
            or ""
        ).strip()
        if not external_id:
            external_id = f"flashship-{uuid.uuid4().hex[:10]}"

        return FlashshipSubmitResult(
            external_submission_id=external_id,
            raw_response=response_data if isinstance(response_data, dict) else {"data": response_data},
        )
