"""Private Bot registration entrypoint, unmounted until shared ports are commissioned."""
import re
from urllib.parse import urlsplit, unquote
from january_customer_workflow import snowflake, ref


def _approved_link(url, endpoint, identity):
    # Endpoint is independently configured by the host; never the editor URL.
    if type(url) is not str or type(endpoint) is not str or len(url) > 2048:
        return False
    if not re.fullmatch(r"[A-Za-z0-9:/?&=._~%+\-]+", url):
        return False
    base, actual = urlsplit(endpoint), urlsplit(url)
    if (base.scheme != 'https' or not base.hostname or base.username or base.password
            or base.query or base.fragment or base.path.rstrip('/').endswith('/edit')):
        return False
    if (actual.scheme, actual.netloc, actual.path) != (base.scheme, base.netloc, base.path):
        return False
    if actual.fragment or not actual.query:
        return False
    # The port must issue an opaque, server-bound continuation, not prefill a
    # customer's raw Discord identity or rely on editable form fields as proof.
    # Deny malformed or nested escapes rather than guessing how many times
    # the approved respondent handler may decode a continuation.
    if re.search(r'%(?![0-9A-Fa-f]{2})', url):
        return False
    try:
        decoded = unquote(url, errors='strict')
    except UnicodeError:
        return False
    if '%' in decoded or any(ord(c) < 32 or ord(c) == 127 for c in decoded):
        return False
    return all(value not in decoded for value in identity.values())


async def private_registration_request(interaction, *, guild_id, respondent_endpoint,
                                       request_registration):
    """Use an existing approved service for a new or resumed registration.

    The trusted host port receives the actual SDK interaction and identity, and
    returns a current admitted result with exact identity. A form-ready result
    also requires a durable registrationRef and an opaque bound respondentUrl.
    The service owns verification, expiry, deduplication and persistence. This
    adapter creates no customer, proof, token, database or notification.
    """
    await interaction.response.defer(ephemeral=True, thinking=True)
    message = 'Registration is unavailable right now. You can still place an order with store staff.'
    try:
        guild = snowflake(interaction.guild_id)
        if type(guild_id) is not str or guild != guild_id or interaction.user.bot is not False:
            raise ValueError('Invalid interaction')
        identity = dict(guildId=guild, discordUserId=snowflake(interaction.user.id),
                        interactionRef=snowflake(interaction.id))
        result = await request_registration(interaction, dict(identity))
        if result.get('identity') != identity or result.get('admitted') is not True:
            raise ValueError('Registration not admitted')
        state = result.get('state')
        if state == 'form-ready':
            ref(result['registrationRef'])
            url = result['respondentUrl']
            if not _approved_link(url, respondent_endpoint, identity):
                raise ValueError('Unapproved registration link')
            message = ('Complete your Hobby Corner registration using this private form: <' + url +
                       '>\nSubmitting the form does not yet verify or link your store account.')
        elif state == 'submitted':
            message = 'Your registration has already been submitted and is awaiting verification.'
        elif state == 'linked':
            message = 'Your Hobby Corner account is already linked. No new registration is needed.'
        elif state == 'verification-required':
            message = 'An existing account may need verification. Use the private account-linking option or ask store staff.'
    except Exception:
        pass  # Generic private response; no retry or disclosure of provider errors.
    await interaction.followup.send(message, ephemeral=True)
