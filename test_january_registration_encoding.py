"""Targeted regression for private registration continuation URL encoding."""
import unittest
from january_registration_request import _approved_link


class RegistrationEncodingTests(unittest.TestCase):
    endpoint = 'https://example.invalid/registration'
    identity = {'guildId': '123456789012345678', 'discordUserId': '123456789012345679',
                'interactionRef': '123456789012345680'}

    def check(self, query):
        return _approved_link(self.endpoint + '?' + query, self.endpoint, self.identity)

    def test_opaque_url(self):
        self.assertTrue(self.check('usp=pp_url&entry.42=opaque-fixture_123'))

    def test_single_encoded_opaque_value(self):
        self.assertTrue(self.check('continuation=opaque%2Dfixture'))

    def test_raw_and_encoded_identifiers(self):
        for value in self.identity.values():
            for prefix in ('%', '%25', '%2525'):
                encoded = ''.join(prefix + format(ord(c), '02X') for c in value)
                with self.subTest(prefix=prefix, field=value):
                    self.assertFalse(self.check('continuation=' + encoded))
            self.assertFalse(self.check('continuation=' + value))

    def test_malformed_percent_escapes(self):
        for token in ('opaque%', 'opaque%Z1', 'opaque%2'):
            with self.subTest(token=token):
                self.assertFalse(self.check('continuation=' + token))

    def test_encoded_control_characters(self):
        for token in ('opaque%00', 'opaque%0A', 'opaque%7F', 'opaque%0D'):
            with self.subTest(token=token):
                self.assertFalse(self.check('continuation=' + token))

    def test_invalid_utf8(self):
        self.assertFalse(self.check('continuation=opaque%FF'))
