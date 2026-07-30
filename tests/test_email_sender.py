import os
from unittest.mock import patch, MagicMock
import pytest
from notifications.email_sender import send_email, send_email_with_attachment, validate_config

_SMTP_ENV = {
    "SMTP_HOST": "smtp.example.com",
    "SMTP_PORT": "587",
    "SMTP_SENDER": "sender@example.com",
}


def _mock_smtp():
    mock_server = MagicMock()
    mock_class = MagicMock()
    mock_class.return_value.__enter__.return_value = mock_server
    mock_class.return_value.__exit__.return_value = False
    return mock_class, mock_server


class TestSendEmail:
    def test_send_message_is_called(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email(["to@example.com"], "Subject", "Body")
        mock_server.send_message.assert_called_once()

    def test_correct_subject_header(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email(["to@example.com"], "My Subject", "Body")
        msg = mock_server.send_message.call_args[0][0]
        assert msg["Subject"] == "My Subject"

    def test_from_header_uses_smtp_sender_env(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email(["to@example.com"], "subj", "body")
        msg = mock_server.send_message.call_args[0][0]
        assert msg["From"] == "sender@example.com"

    def test_single_receiver_in_to_header(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email(["only@example.com"], "subj", "body")
        msg = mock_server.send_message.call_args[0][0]
        assert msg["To"] == "only@example.com"

    def test_multiple_receivers_comma_joined(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email(["a@x.com", "b@x.com"], "subj", "body")
        msg = mock_server.send_message.call_args[0][0]
        assert "a@x.com" in msg["To"] and "b@x.com" in msg["To"]

    def test_starttls_is_called(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email(["to@example.com"], "subj", "body")
        mock_server.starttls.assert_called_once()

    def test_html_body_added_as_alternative(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email(["to@example.com"], "subj", "plain", html_body="<b>html</b>")
        msg = mock_server.send_message.call_args[0][0]
        content_types = [p.get_content_type() for p in msg.walk()]
        assert "text/html" in content_types

    def test_smtp_failure_reraises(self):
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", side_effect=OSError("refused")):
            with pytest.raises(OSError):
                send_email(["to@example.com"], "subj", "body")

    def test_smtp_constructed_with_correct_host_and_port(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email(["to@example.com"], "subj", "body")
        mock_class.assert_called_once_with("smtp.example.com", 587)


class TestSendEmailWithAttachment:
    def test_attachment_filename_present_in_message(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email_with_attachment(
                ["to@example.com"], "subj", "body",
                attachment_bytes=b"fake-xlsx",
                attachment_filename="report.xlsx",
            )
        msg = mock_server.send_message.call_args[0][0]
        filenames = [part.get_filename() for part in msg.walk()]
        assert "report.xlsx" in filenames

    def test_attachment_bytes_are_sent(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email_with_attachment(
                ["to@example.com"], "subj", "body",
                attachment_bytes=b"binary-content",
                attachment_filename="report.xlsx",
            )
        msg = mock_server.send_message.call_args[0][0]
        payloads = [part.get_payload(decode=True) for part in msg.walk() if part.get_filename()]
        assert b"binary-content" in payloads

    def test_html_body_included_with_attachment(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email_with_attachment(
                ["to@example.com"], "subj", "plain",
                attachment_bytes=b"data",
                attachment_filename="r.xlsx",
                html_body="<b>html</b>",
            )
        msg = mock_server.send_message.call_args[0][0]
        content_types = [p.get_content_type() for p in msg.walk()]
        assert "text/html" in content_types

    def test_send_message_called_once(self):
        mock_class, mock_server = _mock_smtp()
        with patch.dict(os.environ, _SMTP_ENV), patch("smtplib.SMTP", mock_class):
            send_email_with_attachment(
                ["to@example.com"], "subj", "body",
                attachment_bytes=b"data",
                attachment_filename="r.xlsx",
            )
        mock_server.send_message.assert_called_once()


class TestValidateConfig:
    def test_passes_when_both_vars_set(self):
        with patch.dict(os.environ, {"SMTP_HOST": "smtp.example.com", "SMTP_SENDER": "s@x.com"}):
            validate_config()  # should not raise

    def test_raises_when_smtp_host_missing(self):
        env = {"SMTP_SENDER": "s@x.com"}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(EnvironmentError, match="SMTP_HOST"):
                validate_config()

    def test_raises_when_smtp_sender_missing(self):
        env = {"SMTP_HOST": "smtp.example.com"}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(EnvironmentError, match="SMTP_SENDER"):
                validate_config()

    def test_raises_when_both_missing(self):
        with patch.dict(os.environ, {}, clear=True):
            with pytest.raises(EnvironmentError) as exc_info:
                validate_config()
        assert "SMTP_HOST" in str(exc_info.value)
        assert "SMTP_SENDER" in str(exc_info.value)

    def test_raises_when_smtp_host_is_empty_string(self):
        env = {"SMTP_HOST": "", "SMTP_SENDER": "s@x.com"}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(EnvironmentError, match="SMTP_HOST"):
                validate_config()
