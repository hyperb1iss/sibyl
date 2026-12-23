"""What the password reset email says, and what it refuses to pass through as markup."""

from sibyl.email import PasswordResetEmail


def test_reset_email_carries_the_link_and_how_long_it_lasts() -> None:
    email = PasswordResetEmail(
        reset_url="https://sibyl.example.com/reset-password?token=abc&next=1", expires_in_minutes=30
    )

    html = email.render_html()

    assert 'href="https://sibyl.example.com/reset-password?token=abc&amp;next=1"' in html
    assert "for 30 minutes" in html
    assert "https://sibyl.example.com/reset-password?token=abc&next=1" in email.render_text()


def test_reset_email_shows_a_name_as_text() -> None:
    email = PasswordResetEmail(
        reset_url="https://sibyl.example.com/r", user_name='<a href="https://evil.example">Sam</a>'
    )

    html = email.render_html()

    assert "evil.example" in html
    assert '<a href="https://evil.example">' not in html
