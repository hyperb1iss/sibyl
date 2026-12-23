"""The email Sibyl sends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from html import escape

_FONT = "Saira, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif"


@dataclass
class EmailTemplate(ABC):
    """Base class for email templates."""

    @property
    @abstractmethod
    def subject(self) -> str:
        """Email subject line."""
        ...

    @abstractmethod
    def render_html(self) -> str:
        """Render HTML version of email."""
        ...

    def render_text(self) -> str | None:
        """Render plain text version (optional)."""
        return None

    def _wrap_html(self, *, heading: str, body: str, action: str, url: str, footer: str) -> str:
        """One message with one button. Every argument is text and gets escaped here.

        Mail clients drop stylesheets, SVG and most layout, so this is tables,
        inline styles and flat color. It is light because clients that force a
        dark mode invert light mail well and dark mail badly.
        """
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{escape(self.subject)}</title>
</head>
<body style="margin: 0; padding: 0; background-color: #f3eeff;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color: #f3eeff;">
        <tr>
            <td align="center" style="padding: 40px 16px;">
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width: 560px; font-family: {_FONT}; color: #120a24;">
                    <tr>
                        <td style="padding: 0 32px 16px; font-size: 22px; font-weight: 800;">Sibyl</td>
                    </tr>
                    <tr>
                        <td style="padding: 36px 32px 40px; background-color: #ffffff;">
                            <h1 style="margin: 0 0 16px; font-size: 34px; line-height: 1.1; font-weight: 800;">{escape(heading)}</h1>
                            <p style="margin: 0 0 28px; font-size: 18px; line-height: 1.5;">{escape(body)}</p>
                            <a href="{escape(url, quote=True)}" style="display: inline-block; padding: 15px 28px; background-color: #e135ff; color: #07050d; font-size: 18px; font-weight: 700; text-decoration: none;">{escape(action)}</a>
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 20px 32px; font-size: 15px; line-height: 1.5; color: #574a78;">{escape(footer)}</td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
</body>
</html>"""


@dataclass
class PasswordResetEmail(EmailTemplate):
    """Password reset email template."""

    reset_url: str
    user_name: str | None = None
    expires_in_minutes: int = 60

    @property
    def subject(self) -> str:
        return "Reset your Sibyl password"

    @property
    def _body(self) -> str:
        greeting = f"Hi {self.user_name}. " if self.user_name else ""
        return (
            f"{greeting}Someone asked to reset the password for this address. "
            f"This link works once, for {self.expires_in_minutes} minutes."
        )

    @property
    def _footer(self) -> str:
        return "Wasn't you? Ignore this, and your password stays the same."

    def render_html(self) -> str:
        return self._wrap_html(
            heading="pick a new password.",
            body=self._body,
            action="choose a password",
            url=self.reset_url,
            footer=self._footer,
        )

    def render_text(self) -> str:
        return f"""{self._body}

{self.reset_url}

{self._footer}

Sibyl"""
