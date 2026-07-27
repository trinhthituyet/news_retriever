"""Anthropic client construction for the internal Apple gateway."""

import os

import anthropic

from applications.config import ANTHROPIC_BASE_URL, APPLECONNECT_TOKEN_CMD


def anthropic_client() -> anthropic.Anthropic:
    """Build an Anthropic client authenticated via an appleconnect OAuth token.

    Tokens are short-lived, so a fresh one is fetched per call.
    """
    auth_token = os.popen(APPLECONNECT_TOKEN_CMD).read().split()[-1]
    return anthropic.Anthropic(auth_token=auth_token, base_url=ANTHROPIC_BASE_URL)
