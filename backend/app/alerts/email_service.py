"""
Sends the one V1 email: "this saved-out-of-stock product is back."

Deliberately not implementing raw SMTP — per the roadmap, a transactional
provider (Resend, Postmark, SES, etc.) handles deliverability concerns
(SPF/DKIM, bounce handling, retries) that aren't worth re-solving here.

Until app.config.Settings.email_provider_api_key is set, this logs
instead of sending, so the rest of the alert flow (recording alerts,
detecting the restock, marking triggered_at) can be built and tested
without a live email account.
"""
from __future__ import annotations

import logging

from app.config import get_settings

logger = logging.getLogger("shopdeck.alerts")
settings = get_settings()


def send_back_in_stock_email(*, to: str, product) -> None:
    subject = f"Back in stock: {product.name}"
    body = (
        f"{product.name} is back in stock.\n\n"
        f"View it here: {product.original_url}\n\n"
        f"— ShopDeck"
    )

    if not settings.email_provider_api_key:
        logger.info("[email:dev-mode, not sent] to=%s subject=%r body=%r", to, subject, body)
        return

    # Example Resend integration (swap for whichever provider is configured):
    #
    # import httpx
    # httpx.post(
    #     "https://api.resend.com/emails",
    #     headers={"Authorization": f"Bearer {settings.email_provider_api_key}"},
    #     json={
    #         "from": settings.email_from_address,
    #         "to": [to],
    #         "subject": subject,
    #         "text": body,
    #     },
    #     timeout=10,
    # )
    logger.info("[email:provider not wired] to=%s subject=%r", to, subject)
