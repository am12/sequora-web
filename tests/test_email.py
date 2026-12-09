"""Email-provider failures must reach the sign-in form as actionable errors."""

import smtplib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from server.auth import AuthError, _send_smtp


class SmtpDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(
            email_from='Sequora <sign-in@example.org>',
            email_settings={'smtp_host': 'smtp.example.org', 'smtp_port': 465,
                            'smtp_tls': 'implicit', 'smtp_user': 'api_token', 'password': 'private-test-secret'},
        )

    def delivery_error(self, exception, method='send_message'):
        with patch('server.auth.smtplib.SMTP_SSL') as factory:
            smtp = factory.return_value.__enter__.return_value
            getattr(smtp, method).side_effect = exception
            with self.assertRaises(AuthError) as caught:
                _send_smtp(self.cfg, 'user@example.org', 'code body', '<p>code body</p>')
        self.assertNotIn('private-test-secret', str(caught.exception))
        return caught.exception

    def test_unverified_destination_is_a_policy_error(self):
        error = self.delivery_error(smtplib.SMTPRecipientsRefused({
            'user@example.org': (550, b"5.7.1 destination address is not a verified address; the account's plan allows sending only to verified addresses"),
        }))
        self.assertEqual(error.status, 403)
        self.assertEqual(error.code, 'email_recipient_unverified')
        self.assertIn("email-service plan", str(error))

    def test_rejected_destination_is_distinct_from_a_plan_restriction(self):
        error = self.delivery_error(smtplib.SMTPRecipientsRefused({'user@example.org': (550, b'Unknown mailbox')}))
        self.assertEqual(error.status, 400)
        self.assertEqual(error.code, 'email_recipient_rejected')

    def test_bad_credentials_are_a_configuration_error(self):
        error = self.delivery_error(smtplib.SMTPAuthenticationError(535, b'Authentication failed'), 'login')
        self.assertEqual(error.status, 503)
        self.assertEqual(error.code, 'email_configuration')

    def test_timeout_is_a_temporary_delivery_failure(self):
        error = self.delivery_error(TimeoutError('Connection timed out'))
        self.assertEqual(error.status, 503)
        self.assertEqual(error.code, 'email_unavailable')

    def test_accepted_delivery_submits_message(self):
        with patch('server.auth.smtplib.SMTP_SSL') as factory:
            smtp = factory.return_value.__enter__.return_value
            _send_smtp(self.cfg, 'user@example.org', 'code body', '<p>code body</p>')
            smtp.login.assert_called_once_with('api_token', 'private-test-secret')
            message = smtp.send_message.call_args.args[0]
            self.assertEqual(message['To'], 'user@example.org')
            self.assertEqual(message['From'], self.cfg.email_from)


if __name__ == '__main__':
    unittest.main()
