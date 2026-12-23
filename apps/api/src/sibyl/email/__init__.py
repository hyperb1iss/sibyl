"""Email module for transactional emails via Resend."""

from sibyl.email.client import EmailClient, get_email_client
from sibyl.email.templates import EmailTemplate, PasswordResetEmail

__all__ = [
    "EmailClient",
    "EmailTemplate",
    "PasswordResetEmail",
    "get_email_client",
]
